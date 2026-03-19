# PC Assistant — Multi-Agent MVP

A multi-agent PC assistant using LangGraph-style orchestration, A2A protocol, Gemini as planner/reviewer, and phi4 (Ollama) as worker LLM.

## Architecture

```
User Query
    │
    ▼
[Planner — Gemini]  ←── decomposes query into A2ATask list
    │
    ├──HTTP POST /execute──► [System Worker :8001]  (psutil + phi4)
    ├──HTTP POST /execute──► [File Worker   :8002]  (pathlib + phi4)
    └──HTTP POST /execute──► [Web Worker    :8003]  (httpx + phi4)
    │
    ▼
[Reviewer — Gemini]  ←── synthesizes results into final answer
    │
    ▼
FastAPI SSE ──► Browser UI (chat + execution log + approval gates)
```

## Setup

### 1. Clone and install
```bash
cd pc_assistant
python -m venv venv
venv\Scripts\activate          # Windows
pip install -r requirements.txt
```

### 2. Configure API key
```bash
copy .env.example .env
# Edit .env — add your GEMINI_API_KEY
```

### 3. Start Ollama (separate terminal)
```bash
ollama serve
ollama pull phi4   # if not already pulled
```

### 4. Run tests first
```bash
python run_tests.py
```

### 5. Start workers (Terminal 1)
```bash
python start_workers.py
```

### 6. Start main app (Terminal 2)
```bash
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

### 7. Open browser
```
http://localhost:8000
```

## Example Queries

| Query | Workers Used | Approval? |
|-------|-------------|-----------|
| "What's using the most CPU?" | system | No |
| "Show my system stats" | system | No |
| "Find files larger than 500MB in Downloads" | files | No |
| "Delete C:\Users\me\Downloads\old_video.mp4" | files | ✅ Yes |
| "Search for best free VPN 2024 and summarize" | web | No |
| "Download https://example.com/file.zip" | web | ✅ Yes |
| "Kill process named chrome.exe" | system | ✅ Yes |

## Connection Lights (top-right)
- **Gemini** — Planner/Reviewer API online
- **Ollama** — Local phi4 model available
- **System / Files / Web** — Individual worker agents

## Running Tests Only
```bash
# All tests (recommended before first run)
python run_tests.py

# Single component
pytest tests/test_connectivity.py -v
pytest tests/test_worker_system.py -v
```

## Ports
| Service | Port |
|---------|------|
| Main UI + Planner | 8000 |
| System Worker | 8001 |
| File Worker | 8002 |
| Web Worker | 8003 |
| Ollama | 11434 |
