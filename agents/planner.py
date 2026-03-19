"""
Planner Agent (Gemini-powered)
================================
1. Receives user query
2. Calls Gemini to decompose into A2A tasks
3. Dispatches tasks to worker agents via HTTP
4. Calls Gemini reviewer to synthesize final answer
5. Streams status back via SSE
"""

import json
import httpx
import google.generativeai as genai
from config import GEMINI_API_KEY, WORKER_URLS
from agents.a2a_protocol import A2ATask, A2AResult

genai.configure(api_key=GEMINI_API_KEY)

PLANNER_SYSTEM_PROMPT = """You are a PC assistant planner. Given a user query, decompose it into tasks for specialist worker agents.

Available workers:
- "system": handles process listing, CPU/RAM stats, killing processes
- "files": handles finding large files, listing directories, deleting files
- "web": handles web search, URL summarization, file downloads

Respond ONLY with valid JSON — a list of task objects:
[
  {
    "task_type": "system"|"files"|"web",
    "action": "<specific action>",
    "params": { ... },
    "requires_approval": true|false
  }
]

Rules:
- requires_approval=true for: killing processes, deleting files, downloading executables
- requires_approval=false for: read-only operations (listing, searching, summarizing)
- Keep params minimal and concrete
- Max 4 tasks per query

Actions per worker:
system: list_processes, get_system_stats, kill_process
files: find_large_files, list_directory, delete_file
web: search_and_summarize, fetch_and_summarize, download_file
"""

REVIEWER_SYSTEM_PROMPT = """You are a senior reviewer. Given worker results, write a clear, concise answer to the user.
- Summarize findings in plain English
- If there were errors, explain what failed and why
- If approval is needed, state exactly what will happen
- Keep response under 200 words unless detail is needed
- DO NOT repeat raw data dumps — summarize meaningfully"""


async def plan(user_query: str) -> list[A2ATask]:
    """Use Gemini to decompose user query into worker tasks."""
    model = genai.GenerativeModel("gemini-2.5-flash")
    response = model.generate_content(
        f"{PLANNER_SYSTEM_PROMPT}\n\nUser query: {user_query}"
    )
    text = response.text.strip()
    # Strip markdown fences if present
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    tasks_raw = json.loads(text.strip())
    return [A2ATask(**t) for t in tasks_raw]


async def dispatch_task(task: A2ATask) -> A2AResult:
    """Send a single A2A task to the appropriate worker."""
    url = WORKER_URLS.get(task.task_type)
    if not url:
        return A2AResult(task_id=task.task_id, status="error", error=f"Unknown worker: {task.task_type}")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{url}/execute", json=task.model_dump())
            resp.raise_for_status()
            return A2AResult(**resp.json())
    except httpx.ConnectError:
        return A2AResult(task_id=task.task_id, status="error", error=f"Worker '{task.task_type}' is offline at {url}")
    except Exception as e:
        return A2AResult(task_id=task.task_id, status="error", error=str(e))


async def review(user_query: str, results: list[A2AResult]) -> str:
    """Use Gemini reviewer to synthesize final answer from worker results."""
    model = genai.GenerativeModel("gemini-1.5-flash")
    results_text = json.dumps([r.model_dump() for r in results], indent=2)
    response = model.generate_content(
        f"{REVIEWER_SYSTEM_PROMPT}\n\nOriginal user query: {user_query}\n\nWorker results:\n{results_text}"
    )
    return response.text.strip()


async def run_pipeline(user_query: str, approval_store: dict, event_queue):
    """
    Full pipeline: plan → dispatch → review → stream events.
    approval_store: shared dict { task_id: bool } for approved/rejected tasks
    event_queue: asyncio.Queue for SSE events
    """
    async def emit(event_type: str, data: dict):
        await event_queue.put({"type": event_type, "data": data})

    await emit("status", {"message": "🧠 Planner: analysing your query..."})

    # Step 1: Plan
    try:
        tasks = await plan(user_query)
    except Exception as e:
        await emit("error", {"message": f"Planning failed: {e}"})
        return

    await emit("plan", {"tasks": [t.model_dump() for t in tasks]})

    # Step 2: Dispatch each task
    results = []
    for task in tasks:
        if task.requires_approval:
            await emit("approval_required", {
                "task_id": task.task_id,
                "action": task.action,
                "params": task.params,
                "description": f"Worker '{task.task_type}' wants to run '{task.action}' with params: {task.params}"
            })
            # Wait for approval (poll approval_store)
            import asyncio
            for _ in range(60):  # 60s timeout
                if task.task_id in approval_store:
                    break
                await asyncio.sleep(1.0)

            if not approval_store.get(task.task_id, False):
                results.append(A2AResult(
                    task_id=task.task_id,
                    status="error",
                    error="User rejected this action.",
                    summary="Action was rejected by user."
                ))
                await emit("status", {"message": f"⛔ Task {task.task_id} rejected by user."})
                continue

        await emit("status", {"message": f"⚙️ Dispatching to {task.task_type} worker: {task.action}"})
        result = await dispatch_task(task)
        results.append(result)

        status_icon = "✅" if result.status == "success" else "❌"
        await emit("task_result", {
            "task_id": task.task_id,
            "status": result.status,
            "summary": result.summary or result.error,
            "icon": status_icon
        })

        import datetime
        with open("actions.log", "a", encoding="utf-8") as f:
            log_entry = {
                "timestamp": datetime.datetime.now().isoformat(),
                "task_id": task.task_id,
                "task_type": task.task_type,
                "action": task.action,
                "params": task.params,
                "status": result.status,
                "summary": result.summary or result.error
            }
            f.write(json.dumps(log_entry) + "\n")

    # Step 3: Review -> ON DEMAND (we just send results to the UI)
    await emit("status", {"message": "Execution complete. Ready for review."})
    await emit("results_ready", {"results": [r.model_dump() for r in results], "query": user_query})
    await emit("done", {})
