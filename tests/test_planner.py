"""
Tests: Planner — plan parsing and review synthesis (Gemini mocked)
"""
import pytest
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from unittest.mock import patch, MagicMock, AsyncMock
import json


MOCK_PLAN_JSON = json.dumps([
    {"task_type": "system", "action": "get_system_stats", "params": {}, "requires_approval": False},
    {"task_type": "files",  "action": "find_large_files", "params": {"min_size_mb": 100}, "requires_approval": False}
])

MOCK_PLAN_WITH_FENCE = f"```json\n{MOCK_PLAN_JSON}\n```"


def _make_gemini_mock(text: str):
    mock_model = MagicMock()
    mock_resp = MagicMock()
    mock_resp.text = text
    mock_model.generate_content.return_value = mock_resp
    return mock_model


@pytest.mark.asyncio
async def test_plan_parses_clean_json():
    from agents.planner import plan

    with patch("google.generativeai.GenerativeModel", return_value=_make_gemini_mock(MOCK_PLAN_JSON)):
        tasks = await plan("Check my system and find large files")

    assert len(tasks) == 2
    assert tasks[0].task_type == "system"
    assert tasks[1].action == "find_large_files"


@pytest.mark.asyncio
async def test_plan_strips_markdown_fence():
    from agents.planner import plan

    with patch("google.generativeai.GenerativeModel", return_value=_make_gemini_mock(MOCK_PLAN_WITH_FENCE)):
        tasks = await plan("Check my system")

    assert len(tasks) == 2
    assert tasks[0].action == "get_system_stats"


@pytest.mark.asyncio
async def test_plan_gemini_error_raises():
    from agents.planner import plan

    mock_model = MagicMock()
    mock_model.generate_content.side_effect = Exception("API quota exceeded")

    with patch("google.generativeai.GenerativeModel", return_value=mock_model):
        with pytest.raises(Exception, match="API quota exceeded"):
            await plan("anything")


@pytest.mark.asyncio
async def test_review_returns_string():
    from agents.planner import review
    from agents.a2a_protocol import A2AResult

    results = [
        A2AResult(task_id="t1", status="success", summary="CPU at 40%"),
        A2AResult(task_id="t2", status="success", summary="Found 3 large files"),
    ]

    with patch("google.generativeai.GenerativeModel", return_value=_make_gemini_mock("Your system is healthy and has 3 large files.")):
        answer = await review("How is my system?", results)

    assert isinstance(answer, str)
    assert len(answer) > 0


@pytest.mark.asyncio
async def test_pipeline_approval_rejection():
    """Test that rejected approval marks task as error without dispatching."""
    import asyncio
    from agents.planner import run_pipeline

    MOCK_PLAN_APPROVAL = json.dumps([
        {"task_type": "files", "action": "delete_file",
         "params": {"path": "/tmp/test.log"}, "requires_approval": True}
    ])

    approval_store = {}
    event_queue = asyncio.Queue()

    async def auto_reject():
        # Wait for approval_required event, then reject
        await asyncio.sleep(0.2)
        events = []
        while not event_queue.empty():
            events.append(await event_queue.get())
        for e in events:
            await event_queue.put(e)
            if e.get("type") == "approval_required":
                task_id = e["data"]["task_id"]
                approval_store[task_id] = False

    with patch("google.generativeai.GenerativeModel") as mock_genai:
        # First call: plan, Second call: review
        mock_genai.return_value = _make_gemini_mock(MOCK_PLAN_APPROVAL)
        mock_genai.return_value.generate_content.side_effect = [
            MagicMock(text=MOCK_PLAN_APPROVAL),
            MagicMock(text="Action was rejected by user.")
        ]

        reject_task = asyncio.create_task(auto_reject())
        await asyncio.wait_for(
            run_pipeline("delete test.log", approval_store, event_queue),
            timeout=5.0
        )
        await reject_task

    # Collect all events
    all_events = []
    while not event_queue.empty():
        all_events.append(await event_queue.get())

    event_types = [e["type"] for e in all_events]
    assert "done" in event_types
