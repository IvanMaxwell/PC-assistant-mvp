"""
PC Assistant — Main FastAPI App (port 8000)
=============================================
- Serves the chat UI
- Accepts user queries
- Streams execution events via SSE
- Handles approval responses from UI
"""

import asyncio
import json
import uuid
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import httpx
from config import WORKER_URLS, GEMINI_API_KEY
from agents.planner import run_pipeline, review
from tools.ollama_client import check_ollama_health
from agents.a2a_protocol import A2AResult
from typing import List, Any

app = FastAPI(title="PC Assistant", version="1.0")

# Shared state
approval_store: dict[str, bool] = {}          # task_id → approved bool
session_queues: dict[str, asyncio.Queue] = {}  # session_id → event queue


class QueryRequest(BaseModel):
    query: str
    session_id: str


class ApprovalPayload(BaseModel):
    task_id: str
    approved: bool
    session_id: str


class ReviewRequest(BaseModel):
    query: str
    results: List[Any]


@app.get("/", response_class=HTMLResponse)
async def root():
    with open("templates/index.html", "r", encoding="utf-8") as f:
        return f.read()


@app.get("/health/all")
async def health_all():
    """Check connectivity to all workers and Gemini."""
    results = {}

    # Check workers
    for name, url in WORKER_URLS.items():
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{url}/health")
                results[f"worker_{name}"] = resp.json() if resp.status_code == 200 else {"status": "error"}
        except Exception as e:
            results[f"worker_{name}"] = {"status": "offline", "error": str(e)}

    # Check Gemini (lightweight)
    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_API_KEY)
        model = genai.GenerativeModel("gemini-1.5-flash")
        resp = model.generate_content("Say: ok")
        results["gemini"] = {"status": "online", "model": "gemini-1.5-flash"}
    except Exception as e:
        results["gemini"] = {"status": "offline", "error": str(e)}

    # Check Ollama
    results["ollama"] = await check_ollama_health()

    return results


@app.post("/query")
async def submit_query(req: QueryRequest):
    """Accept a user query, create a session queue, start pipeline in background."""
    session_id = req.session_id or str(uuid.uuid4())
    q: asyncio.Queue = asyncio.Queue()
    session_queues[session_id] = q

    async def run():
        await run_pipeline(req.query, approval_store, q)

    asyncio.create_task(run())
    return {"session_id": session_id, "status": "started"}


@app.get("/stream/{session_id}")
async def stream_events(session_id: str):
    """SSE endpoint — client listens here for live execution events."""
    q = session_queues.get(session_id)
    if not q:
        return {"error": "Session not found"}

    async def event_generator():
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=120.0)
                yield f"data: {json.dumps(event)}\n\n"
                if event.get("type") == "done":
                    break
            except asyncio.TimeoutError:
                yield f"data: {json.dumps({'type': 'error', 'data': {'message': 'Stream timeout'}})}\n\n"
                break

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.post("/approve")
async def approve_task(payload: ApprovalPayload):
    """UI sends approval/rejection for a gated task."""
    approval_store[payload.task_id] = payload.approved
    return {"task_id": payload.task_id, "approved": payload.approved}


@app.post("/review")
async def review_results(req: ReviewRequest):
    """Run reviewer on demand."""
    results_objs = [A2AResult(**r) for r in req.results]
    try:
        final_answer = await review(req.query, results_objs)
    except Exception as e:
        final_answer = f"Review failed: {e}"
    return {"final_answer": final_answer}
