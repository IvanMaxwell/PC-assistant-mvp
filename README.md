# PC Assistant — Setup & Run Guide

A single-LLM (phi4/Ollama) agent that can diagnose your PC, manage files,
search the web, and react to system events automatically.

## Project structure

```
pc_assistant/
├── main.py                   ← FastAPI server (entry point)
├── agent.py                  ← LLM agentic loop + tool dispatcher
├── tools.py                  ← All 5 tools (system, file, web, download, command)
├── monitor_bridge.py         ← Connects your monitor.py to the agent
├── config.py                 ← Thresholds, model name, intervals
├── requirements.txt
├── workspace/                ← Sandboxed file area (auto-created)
├── logs/                     ← Monitor + app logs
└── static/
    └── index.html            ← Chat UI (two-column, dark theme)
```

## Step 1 — Copy your existing monitoring files here

Put these files in the project root (same folder as main.py):
- collector.py
- monitor.py
- event_detection_notifier.py
- delta.py

> Note: engine.py is NOT used here. monitor.py's MonitorSystem covers the same
> functionality and is already integrated with EventNotifier. Having both would
> just be redundant. engine.py is safe to keep around but it won't be loaded.

## Step 2 — Install Python dependencies

```bash
pip install -r requirements.txt
```

If WMI fails to install:
```bash
pip install pywin32 wmi --pre
```

For desktop toast notifications (optional):
```bash
pip install win10toast
```

## Step 3 — Make sure Ollama is running with phi4

```bash
ollama serve               # if not already running
ollama pull phi4:latest    # if not already pulled
```

To use qwen2.5vl instead, edit config.py:
```python
MODEL = "qwen2.5vl:7b"
```

## Step 4 — Run the server

Run as administrator (for full WMI metrics):
```bash
python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

Then open: http://localhost:8000

## What each tool does

| Tool | What it does |
|------|-------------|
| `get_system_info` | Reads live CPU/RAM/GPU/disk/processes from monitor. Only returns what the LLM asks for. |
| `file_op` | read/write/list/move/delete/search files. Writes sandboxed to `workspace/` — asks approval to go outside. |
| `web_search` | DuckDuckGo search + optional full page fetch + summarization by LLM |
| `download_file` | Downloads to `workspace/`. Checks for `llm.txt` at the domain root. |
| `run_command` | PowerShell or CMD. Diagnostic and fix commands. Blocks destructive patterns. |

## Monitor → Agent flow

The monitoring system (your existing code) runs in a background thread.
When CPU > 85%, GPU > 85%, or RAM > 13GB, it fires an alert that:
1. Shows in the Activity Log (right column)
2. Auto-triggers the agent to diagnose it (if the chat is open)

You can tune thresholds in `config.py`.

## Known limitations (be realistic)

- **phi4 response time**: 10–30s per LLM call on a 3050. Complex tasks with
  multiple tool calls may exceed 45s. This is a hardware limit, not a code bug.
- **WMI requires admin**: Run the server as administrator for full GPU/service metrics.
  Core CPU/RAM metrics via psutil work without admin.
- **llm.txt**: Very few sites actually have this file yet. Download still works without it.
- **Tool calling reliability**: phi4 supports Ollama's tool-call format but may
  occasionally produce malformed JSON. The agent handles this gracefully.
- **No true A2A**: There's one LLM doing both planning and execution.
  A2A (Agent-to-Agent protocol) requires two separate agent endpoints.
  With one model, the planner/worker split is handled as two prompt stages.

## Example prompts

```
Why is my PC running slow right now?
What processes are using the most CPU?
List files in my Downloads folder
Search for how to fix Windows update errors
Run sfc /scannow and tell me what it found
Download the latest Python installer
Create a file called notes.txt in workspace with my task list
```
