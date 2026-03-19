"""
Tests: Connectivity — verifies A2A HTTP communication between planner and workers.
These tests spin up real FastAPI test clients, no external network needed.
Run this to confirm all worker /health and /execute endpoints are reachable.
"""
import pytest
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from fastapi.testclient import TestClient
from unittest.mock import patch, AsyncMock


# ── Worker health endpoints ──────────────────────────────────────

def test_system_worker_health():
    from agents.worker_system import app
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "online"
    assert data["worker"] == "system"


def test_files_worker_health():
    from agents.worker_files import app
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "online"
    assert data["worker"] == "files"


def test_web_worker_health():
    from agents.worker_web import app
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "online"
    assert data["worker"] == "web"


# ── A2A execute endpoint contract ────────────────────────────────

def test_system_execute_contract():
    """Execute endpoint accepts valid A2ATask JSON and returns A2AResult JSON."""
    from agents.worker_system import app
    client = TestClient(app)

    with patch("tools.ollama_client.ollama_chat", new_callable=AsyncMock) as m, \
         patch("psutil.cpu_percent", return_value=20.0), \
         patch("psutil.virtual_memory", return_value=__import__('unittest').mock.MagicMock(
             total=8e9, used=4e9, percent=50.0)), \
         patch("psutil.disk_usage", return_value=__import__('unittest').mock.MagicMock(
             total=200e9, used=100e9, percent=50.0)):
        m.return_value = "System looks healthy."
        resp = client.post("/execute", json={
            "task_id": "conn01",
            "task_type": "system",
            "action": "get_system_stats",
            "params": {},
            "requires_approval": False,
            "timestamp": "2024-01-01T00:00:00"
        })

    assert resp.status_code == 200
    data = resp.json()
    assert "status" in data
    assert "task_id" in data
    assert data["task_id"] == "conn01"


def test_files_execute_contract():
    from agents.worker_files import app
    import tempfile
    client = TestClient(app)

    with tempfile.TemporaryDirectory() as tmpdir:
        with patch("tools.ollama_client.ollama_chat", new_callable=AsyncMock) as m:
            m.return_value = "No large files."
            resp = client.post("/execute", json={
                "task_id": "conn02",
                "task_type": "files",
                "action": "find_large_files",
                "params": {"directory": tmpdir, "min_size_mb": 9999},
                "requires_approval": False,
                "timestamp": "2024-01-01T00:00:00"
            })

    assert resp.status_code == 200
    data = resp.json()
    assert data["task_id"] == "conn02"
    assert data["status"] == "success"


def test_web_execute_unknown_action():
    from agents.worker_web import app
    client = TestClient(app)
    resp = client.post("/execute", json={
        "task_id": "conn03",
        "task_type": "web",
        "action": "do_something_invalid",
        "params": {},
        "requires_approval": False,
        "timestamp": "2024-01-01T00:00:00"
    })
    assert resp.status_code == 200
    assert resp.json()["status"] == "error"


# ── Planner dispatch — worker offline handling ───────────────────

@pytest.mark.asyncio
async def test_planner_dispatch_worker_offline():
    """Planner gracefully handles ConnectError when worker is down."""
    import httpx
    from agents.planner import dispatch_task
    from agents.a2a_protocol import A2ATask

    task = A2ATask(task_type="system", action="get_system_stats")

    with patch("httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(side_effect=httpx.ConnectError("refused"))
        mock_cls.return_value = mock_client

        result = await dispatch_task(task)

    assert result.status == "error"
    assert "offline" in result.error.lower()


@pytest.mark.asyncio
async def test_planner_dispatch_unknown_worker():
    from agents.planner import dispatch_task
    from agents.a2a_protocol import A2ATask

    # Manually create task with invalid type by bypassing validation
    task = A2ATask(task_type="system", action="test")
    task.task_type = "nonexistent"  # bypass pydantic for this edge-case test

    result = await dispatch_task(task)
    assert result.status == "error"
    assert "Unknown worker" in result.error
