"""
A2A (Agent-to-Agent) Protocol
==============================
Defines the standard message envelope used between Planner and Worker agents.
All communication is HTTP POST JSON using this schema.
"""

from pydantic import BaseModel, Field
from typing import Any, Optional, Literal
from datetime import datetime
import uuid


class A2ATask(BaseModel):
    """Planner → Worker: a unit of work"""
    task_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    task_type: Literal["system", "files", "web"]
    action: str                        # e.g. "list_processes", "find_large_files", "search_and_summarize"
    params: dict[str, Any] = {}
    requires_approval: bool = False    # If True, UI must confirm before worker executes
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat())


class A2AResult(BaseModel):
    """Worker → Planner: result of a task"""
    task_id: str
    status: Literal["success", "error", "pending_approval"]
    data: Any = None                   # Actual result payload
    summary: str = ""                  # Human-readable summary for reviewer
    error: Optional[str] = None
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat())


class ApprovalRequest(BaseModel):
    """Worker → UI: destructive action needs user confirmation"""
    task_id: str
    action: str
    description: str                   # What will happen
    affected_items: list[str] = []     # Files/processes that will be modified


class ApprovalResponse(BaseModel):
    task_id: str
    approved: bool
