"""
main.py — FastAPI server. Single entry point.

Run with:
    python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload

Then open: http://localhost:8000
"""

import asyncio
import logging
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from agent import Agent
from monitor_bridge import MonitorBridge

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("main")

# ── Global state ───────────────────────────────────────────────────────────────
_agent: Agent = None
_bridge: MonitorBridge = None
_event_queue: asyncio.Queue = None
_clients: list[WebSocket] = []


async def broadcast(message: dict) -> None:
    """Send a message to all connected WebSocket clients."""
    dead = []
    for ws in _clients:
        try:
            await ws.send_json(message)
        except Exception:
            dead.append(ws)
    for ws in dead:
        if ws in _clients:
            _clients.remove(ws)


async def _monitor_event_loop() -> None:
    """
    Background task: reads monitor alerts from the queue.
    Broadcasts them to UI. Auto-triggers agent for critical alerts.
    """
    while True:
        try:
            event = await asyncio.wait_for(_event_queue.get(), timeout=0.5)
            await broadcast({"type": "monitor_alert", "event": event})

            if event.get("severity") == "critical" and _clients:
                prompt = (
                    f"⚠️ System alert: {event['name']}. "
                    f"Details: {event.get('details', {})}. "
                    "Diagnose this automatically."
                )
                asyncio.create_task(_agent.handle_message(prompt, broadcast, auto=True))

        except asyncio.TimeoutError:
            continue
        except Exception as e:
            log.error(f"Event loop error: {e}")


# ── App lifespan ───────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _agent, _bridge, _event_queue
    _event_queue = asyncio.Queue()
    _agent = Agent(_event_queue)
    _bridge = MonitorBridge(_event_queue)

    log.info("Starting monitoring system...")
    _bridge.start()

    # Give monitor a moment to collect first snapshot
    await asyncio.sleep(3)

    asyncio.create_task(_monitor_event_loop())
    log.info("PC Assistant ready — open http://localhost:8000")

    yield

    log.info("Shutting down...")
    _bridge.stop()


app = FastAPI(title="PC Assistant", lifespan=lifespan)


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.get("/")
async def root():
    html = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


@app.get("/health")
async def health():
    return {"status": "ok", "monitor_ready": _bridge.is_ready if _bridge else False}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    _clients.append(websocket)

    await websocket.send_json({
        "type": "connected",
        "message": "PC Assistant connected. Monitor is warming up (first data in ~5s).",
    })

    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type", "chat")

            if msg_type == "chat":
                message = data.get("message", "").strip()
                if not message:
                    continue
                asyncio.create_task(_agent.handle_message(message, broadcast))

            elif msg_type == "approve":
                op_id = data.get("op_id")
                if op_id:
                    asyncio.create_task(_agent.approve_pending_op(op_id, broadcast))

            elif msg_type == "deny":
                op_id = data.get("op_id", "")
                await broadcast({
                    "type": "status",
                    "message": f"File operation {op_id} denied by user.",
                })

            elif msg_type == "clear":
                _agent.clear_history()
                await broadcast({"type": "status", "message": "Conversation history cleared."})

    except WebSocketDisconnect:
        pass
    except Exception as e:
        log.error(f"WebSocket error: {e}")
    finally:
        if websocket in _clients:
            _clients.remove(websocket)
