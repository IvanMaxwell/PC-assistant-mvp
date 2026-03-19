"""Tests: A2A Protocol schema validation"""
import pytest
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from agents.a2a_protocol import A2ATask, A2AResult, ApprovalRequest


def test_task_defaults():
    task = A2ATask(task_type="system", action="list_processes")
    assert task.task_id is not None
    assert len(task.task_id) == 8
    assert task.requires_approval is False
    assert task.params == {}


def test_task_with_params():
    task = A2ATask(task_type="files", action="find_large_files",
                   params={"min_size_mb": 200}, requires_approval=True)
    assert task.requires_approval is True
    assert task.params["min_size_mb"] == 200


def test_result_success():
    result = A2AResult(task_id="abc12345", status="success",
                       data={"cpu": 40}, summary="CPU at 40%")
    assert result.error is None
    assert result.data["cpu"] == 40


def test_result_error():
    result = A2AResult(task_id="abc12345", status="error", error="Worker offline")
    assert result.status == "error"
    assert "offline" in result.error


def test_approval_request():
    req = ApprovalRequest(task_id="abc", action="delete_file",
                          description="Will delete test.log",
                          affected_items=["test.log"])
    assert req.affected_items == ["test.log"]


def test_invalid_task_type():
    with pytest.raises(Exception):
        A2ATask(task_type="hacker", action="do_evil")
