"""
Tests: System Worker — unit tests using mocked psutil
"""
import pytest
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from unittest.mock import patch, MagicMock, AsyncMock
from agents.a2a_protocol import A2ATask


# Mock ollama so tests don't need Ollama running
@pytest.fixture(autouse=True)
def mock_ollama():
    with patch("tools.ollama_client.ollama_chat", new_callable=AsyncMock) as m:
        m.return_value = "Mocked summary"
        yield m


@pytest.mark.asyncio
async def test_get_system_stats():
    from agents.worker_system import get_system_stats
    task = A2ATask(task_type="system", action="get_system_stats")

    with patch("psutil.cpu_percent", return_value=42.5), \
         patch("psutil.virtual_memory", return_value=MagicMock(
             total=16e9, used=8e9, percent=50.0)), \
         patch("psutil.disk_usage", return_value=MagicMock(
             total=500e9, used=250e9, percent=50.0)):
        result = await get_system_stats(task)

    assert result.status == "success"
    assert result.data["cpu_percent"] == 42.5
    assert result.data["ram_percent"] == 50.0


@pytest.mark.asyncio
async def test_list_processes():
    from agents.worker_system import list_processes
    task = A2ATask(task_type="system", action="list_processes", params={"top_n": 3})

    fake_procs = [
        MagicMock(info={"pid": 1, "name": "chrome", "cpu_percent": 30.0, "memory_percent": 5.0, "status": "running"}),
        MagicMock(info={"pid": 2, "name": "python", "cpu_percent": 10.0, "memory_percent": 2.0, "status": "running"}),
    ]

    with patch("psutil.process_iter", return_value=fake_procs):
        result = await list_processes(task)

    assert result.status == "success"
    assert len(result.data["processes"]) <= 3


@pytest.mark.asyncio
async def test_kill_process_not_found():
    from agents.worker_system import kill_process
    import psutil
    task = A2ATask(task_type="system", action="kill_process",
                   params={"pid": 99999}, requires_approval=True)

    with patch("psutil.Process", side_effect=psutil.NoSuchProcess(99999)):
        result = await kill_process(task)

    assert result.status == "error"
    assert "not found" in result.error


@pytest.mark.asyncio
async def test_kill_process_access_denied():
    from agents.worker_system import kill_process
    import psutil
    task = A2ATask(task_type="system", action="kill_process",
                   params={"pid": 4}, requires_approval=True)

    with patch("psutil.Process", side_effect=psutil.AccessDenied(4)):
        result = await kill_process(task)

    assert result.status == "error"
    assert "Access denied" in result.error


@pytest.mark.asyncio
async def test_unknown_action():
    from agents.worker_system import app
    from fastapi.testclient import TestClient
    client = TestClient(app)
    resp = client.post("/execute", json={
        "task_id": "test01",
        "task_type": "system",
        "action": "hack_the_planet",
        "params": {},
        "requires_approval": False,
        "timestamp": "2024-01-01T00:00:00"
    })
    data = resp.json()
    assert data["status"] == "error"
    assert "Unknown action" in data["error"]
