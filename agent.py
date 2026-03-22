"""
agent.py — Agentic loop using Ollama phi4 with native tool calling.

Architecture (single-LLM, two stages):
  Stage 1 — Planner: Given user message + system context, output a brief plan.
  Stage 2 — Worker:  Execute the plan step by step using tools.
             Loop until: (a) no more tool calls, or (b) MAX_TOOL_ITERATIONS reached.

Why not true A2A? With one model, there's no second agent to send HTTP messages to.
Simulating planner/worker as two prompt stages is equivalent and much faster.

Tool calling: Ollama phi4 supports the OpenAI tool-call format via /api/chat.
If a model doesn't support it natively, we fall back to parsing JSON from the response.
"""

import json
import logging
import asyncio
import uuid
import re
from typing import Callable, Awaitable

import httpx

import config
import tools as tool_fns

log = logging.getLogger("agent")

# ── Tool definitions (sent to Ollama with every request) ──────────────────────

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_system_info",
            "description": (
                "Read live PC metrics from the monitoring system. "
                "ONLY request the fields you actually need."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "fields": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["cpu", "memory", "disk", "network", "gpu",
                                     "processes", "services", "static", "context"],
                        },
                        "description": "Metric groups to fetch",
                    }
                },
                "required": ["fields"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_op",
            "description": (
                "File system operations. Has full access to read/write/move/delete "
                "anywhere on the system."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["read", "write", "list", "move", "delete", "search"],
                    },
                    "path":        {"type": "string", "description": "File or directory path"},
                    "content":     {"type": "string", "description": "Content for write op"},
                    "destination": {"type": "string", "description": "Destination path for move"},
                    "pattern":     {"type": "string", "description": "Glob pattern for search"},
                },
                "required": ["operation", "path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the internet via DuckDuckGo. Optionally fetch page content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query":     {"type": "string"},
                    "fetch_top": {
                        "type": "integer",
                        "description": "Number of top results to fully fetch (0=snippets only). Use 1-2 max.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "download_file",
            "description": "Download a file to the system. Relative paths go to Downloads folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url":      {"type": "string"},
                    "filename": {"type": "string", "description": "Name to save the file as"},
                },
                "required": ["url", "filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": (
                "Run a Windows shell command. Use for: diagnostics (ipconfig, netstat, sfc, "
                "Get-Process), quick fixes (Clear-DnsClientCache, Restart-Service), "
                "or file automation (Copy-Item, Get-ChildItem). "
                "Destructive commands are blocked."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "shell": {
                        "type": "string",
                        "enum": ["powershell", "cmd"],
                        "description": "Default: powershell",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "monitor_query",
            "description": "Perform a time-series query for a specific metric path. Returns stats and anomalies.",
            "parameters": {
                "type": "object",
                "properties": {
                    "metric_path": {
                        "type": "string",
                        "description": "Dot-separated path (e.g., 'live.cpu.utilization_percent', 'live.gpu[0].utilization_percent')"
                    },
                    "duration_s": {
                        "type": "number",
                        "description": "How long to collect data (seconds). Max 300."
                    },
                    "poll_interval_s": {
                        "type": "number",
                        "description": "Sampling interval (seconds). Resolution."
                    }
                },
                "required": ["metric_path"],
            },
        },
    },
]

SYSTEM_PROMPT = """You are a PC assistant agent on Windows 10 with a NVIDIA RTX 3050 (8GB VRAM).
You can diagnose and fix software problems, manage files, search the web, and automate workflows.

CAPABILITIES:
- get_system_info: read live PC metrics (CPU, RAM, disk, GPU, processes, etc.)
- monitor_query: track a specific metric over time (e.g. "is cpu usage high for 30s?")
- file_op: read/write/move/list/search files ANYWHERE
- web_search: search DuckDuckGo, optionally fetch page content
- download_file: download files from the web (defaults to Downloads folder)
- run_command: run PowerShell or CMD commands for diagnostics/fixes

RULES:
1. When diagnosing an issue: first get relevant system info, then analyze, then act.
2. Always explain what you're doing and why before each tool call.
3. For file operations, you have full read and write access anywhere on the system.
4. For monitor_query: use it when the user asks to "monitor" or "watch" something for a duration.
5. For potentially disruptive commands (restart service, clear cache), briefly warn the user.
5. Be concise. No fluff. Practical advice only.
6. If a task would take >5 tool calls, outline the plan first and ask user to confirm."""


# ── Pending approval store (for file ops outside workspace/) ──────────────────

_pending_approvals: dict[str, dict] = {}


# ══════════════════════════════════════════════════════════════════════════════
# Agent class
# ══════════════════════════════════════════════════════════════════════════════

class Agent:
    def __init__(self, event_queue: asyncio.Queue):
        self._event_queue = event_queue
        self._history: list[dict] = []   # conversation history

    # ── Main entry point ───────────────────────────────────────────────────────

    async def handle_message(
        self,
        user_message: str,
        broadcast: Callable[[dict], Awaitable[None]],
        auto: bool = False,   # True when triggered by monitor alert, not user
    ) -> None:
        """
        Process a user message (or auto-triggered alert) through the agentic loop.
        Sends status updates to all connected WebSocket clients via broadcast().
        """
        prefix = "[AUTO] " if auto else ""
        log.info(f"{prefix}User: {user_message[:80]}")

        self._history.append({"role": "user", "content": user_message})
        self._trim_history()

        await broadcast({"type": "status", "message": "Thinking..."})

        for iteration in range(config.MAX_TOOL_ITERATIONS):
            # Call LLM
            await broadcast({"type": "status", "message": f"Calling LLM (round {iteration + 1})..."})
            response_msg = await self._call_ollama(self._history)

            if response_msg is None:
                await broadcast({"type": "error", "message": "LLM call failed. Is Ollama running?"})
                return

            self._history.append(response_msg)

            # Check for tool calls
            tool_calls = response_msg.get("tool_calls") or []

            # If no native tool calls, try to parse JSON from content (fallback for phi4-mini)
            if not tool_calls:
                content = response_msg.get("content", "")
                try:
                    # Look for JSON blocks/arrays in markdown or plain text
                    potential = re.findall(r"```(?:json)?\s*([\s\S]*?)```|(\[[\s\S]*?\]|\{[\s\S]*?\})", content)
                    raw_snippets = []
                    for m in potential:
                        # findall returns tuples. Get the non-empty group.
                        snippet = (m[0] or m[1]).strip()
                        if len(snippet) > 10: raw_snippets.append(snippet)
                    
                    parsed = []
                    for raw in raw_snippets:
                        try:
                            # Pre-clean common mistakes (trailing commas, comments)
                            clean = re.sub(r",\s*([\]\}])", r"\1", raw)
                            clean = re.sub(r"//.*", "", clean)
                            data = json.loads(clean)
                            if isinstance(data, dict): data = [data]
                            if isinstance(data, list):
                                for item in data:
                                    if not isinstance(item, dict): continue
                                    if "function" in item and "name" in item["function"]:
                                        parsed.append(item)
                                    elif "name" in item:
                                        args = item.get("arguments", item.get("parameters", {}))
                                        if isinstance(args, str):
                                            try: args = json.loads(args)
                                            except: args = {}
                                        parsed.append({
                                            "id": f"call_{uuid.uuid4().hex[:8]}",
                                            "type": "function",
                                            "function": {"name": item["name"], "arguments": args}
                                        })
                        except json.JSONDecodeError:
                            continue
                    if parsed: tool_calls = parsed
                except Exception as e:
                    log.error(f"Fallback parse error: {e}")

            if not tool_calls:
                # No tool calls → final response, stream it to UI
                final_text = response_msg.get("content", "")
                await broadcast({"type": "assistant", "message": final_text})
                log.info(f"Agent done after {iteration + 1} round(s)")
                return

            # Execute all tool calls in this round
            for tc in tool_calls:
                fn_name = tc.get("function", {}).get("name", "")
                fn_args = tc.get("function", {}).get("arguments", {})

                # Parse args if they came as a string
                if isinstance(fn_args, str):
                    try:
                        fn_args = json.loads(fn_args)
                    except json.JSONDecodeError:
                        fn_args = {}

                await broadcast({
                    "type": "tool_call",
                    "tool": fn_name,
                    "args": fn_args,
                })

                tool_result = await asyncio.get_event_loop().run_in_executor(
                    None, _dispatch_tool, fn_name, fn_args
                )

                # Handle approval_required case
                if isinstance(tool_result, dict) and tool_result.get("approval_required"):
                    op_id = str(uuid.uuid4())[:8]
                    _pending_approvals[op_id] = tool_result["pending_op"]
                    await broadcast({
                        "type": "approval_required",
                        "op_id": op_id,
                        "message": tool_result["message"],
                        "pending_op": tool_result["pending_op"],
                    })
                    # Insert a "user declined / not yet approved" result so LLM knows
                    tool_result = {
                        "approval_required": True,
                        "op_id": op_id,
                        "info": "Waiting for user approval. Inform user they need to approve in the UI.",
                    }

                result_str = json.dumps(tool_result, default=str)
                await broadcast({
                    "type": "tool_result",
                    "tool": fn_name,
                    "result_preview": result_str[:300],
                })

                # Append tool result to history. For native tool calls, use "tool" role.
                # For fallback, use "user" role because the assistant message lacks native native tool_calls.
                if response_msg.get("tool_calls"):
                    self._history.append({
                        "role": "tool",
                        "content": result_str,
                    })
                else:
                    self._history.append({
                        "role": "user",
                        "content": f"Tool '{fn_name}' returned:\n{result_str}\nProceed to the next step."
                    })

        # Reached max iterations
        await broadcast({
            "type": "status",
            "message": f"Reached max {config.MAX_TOOL_ITERATIONS} tool rounds. Wrapping up.",
        })
        final_msg = await self._call_ollama(
            self._history + [{"role": "user", "content": "Summarize what you found and what was done."}]
        )
        if final_msg:
            await broadcast({"type": "assistant", "message": final_msg.get("content", "")})

    # ── Approve pending file op ────────────────────────────────────────────────

    async def approve_pending_op(
        self, op_id: str, broadcast: Callable[[dict], Awaitable[None]]
    ) -> None:
        op = _pending_approvals.pop(op_id, None)
        if not op:
            await broadcast({"type": "error", "message": f"No pending op with id {op_id}"})
            return

        await broadcast({"type": "status", "message": f"Approved: executing {op['operation']}..."})
        result = await asyncio.get_event_loop().run_in_executor(
            None, _dispatch_tool, "file_op", {**op, "_approved": True}
        )
        await broadcast({"type": "tool_result", "tool": "file_op (approved)", "result_preview": str(result)[:300]})
        self._history.append({
            "role": "user",
            "content": f"User approved the file operation. Result: {json.dumps(result, default=str)}"
        })
        # Let LLM continue
        await self.handle_message("Continue with the approved operation result.", broadcast)

    # ── Ollama API call ────────────────────────────────────────────────────────

    async def _call_ollama(self, messages: list[dict]) -> dict | None:
        payload = {
            "model": config.MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages,
            "tools": TOOLS,
            "stream": False,
            "options": {
                "num_ctx": 4096,    # context window — increase if phi4 supports more
                "temperature": 0.3, # lower = more deterministic for tool use
            },
        }
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                resp = await client.post(f"{config.OLLAMA_URL}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
                return data.get("message", {})
        except httpx.ConnectError:
            log.error("Cannot connect to Ollama. Is it running on port 11434?")
            return None
        except Exception as e:
            log.error(f"Ollama API error: {e}")
            return None

    # ── History management ─────────────────────────────────────────────────────

    def _trim_history(self) -> None:
        """Keep only the last MAX_HISTORY messages to avoid overflowing context."""
        if len(self._history) > config.MAX_HISTORY:
            self._history = self._history[-config.MAX_HISTORY:]

    def clear_history(self) -> None:
        self._history = []


# ── Tool dispatcher ────────────────────────────────────────────────────────────

def _dispatch_tool(name: str, args: dict) -> dict:
    """Route tool name → actual function. Runs in a thread executor."""
    try:
        if name == "get_system_info":
            return tool_fns.get_system_info(fields=args.get("fields", []))
        elif name == "file_op":
            return tool_fns.file_op(
                operation=args.get("operation", "list"),
                path=args.get("path", "."),
                content=args.get("content"),
                destination=args.get("destination"),
                pattern=args.get("pattern"),
                _approved=args.get("_approved", False),
            )
        elif name == "web_search":
            return tool_fns.web_search(
                query=args.get("query", ""),
                fetch_top=args.get("fetch_top", 0),
            )
        elif name == "download_file":
            return tool_fns.download_file(
                url=args.get("url", ""),
                filename=args.get("filename", "download"),
            )
        elif name == "run_command":
            return tool_fns.run_command(
                command=args.get("command", "echo hello"),
                shell=args.get("shell", "powershell"),
            )
        else:
            return {"error": f"Unknown tool: {name}"}
    except Exception as e:
        log.error(f"Tool '{name}' raised: {e}", exc_info=True)
        return {"error": str(e)}
