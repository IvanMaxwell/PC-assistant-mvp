"""
File Worker Agent — port 8002
==============================
Handles: find_large_files, list_directory, delete_file
Uses: pathlib/os (direct) + phi4 (Ollama) for summarization
SAFETY: delete_file always requires requires_approval=True from planner
"""

import os
from pathlib import Path
from fastapi import FastAPI
from agents.a2a_protocol import A2ATask, A2AResult
from tools.ollama_client import ollama_chat

app = FastAPI(title="File Worker", version="1.0")


@app.get("/health")
async def health():
    return {"status": "online", "worker": "files", "port": 8002}


@app.post("/execute", response_model=A2AResult)
async def execute(task: A2ATask) -> A2AResult:
    try:
        if task.action == "find_large_files":
            return await find_large_files(task)
        elif task.action == "list_directory":
            return await list_directory(task)
        elif task.action == "delete_file":
            return await delete_file(task)
        else:
            return A2AResult(task_id=task.task_id, status="error", error=f"Unknown action: {task.action}")
    except Exception as e:
        return A2AResult(task_id=task.task_id, status="error", error=str(e))


async def find_large_files(task: A2ATask) -> A2AResult:
    directory = task.params.get("directory", str(Path.home()))
    min_size_mb = task.params.get("min_size_mb", 100)
    max_results = task.params.get("max_results", 20)

    min_bytes = min_size_mb * 1024 * 1024
    large_files = []

    try:
        for root, dirs, files in os.walk(directory):
            # Skip system directories on Windows
            dirs[:] = [d for d in dirs if d not in {
                "Windows", "Program Files", "Program Files (x86)",
                "$Recycle.Bin", "System Volume Information", ".git", "node_modules", "__pycache__"
            }]
            for fname in files:
                fpath = Path(root) / fname
                try:
                    size = fpath.stat().st_size
                    if size >= min_bytes:
                        large_files.append({
                            "path": str(fpath),
                            "size_mb": round(size / 1e6, 2),
                            "name": fname
                        })
                except (PermissionError, OSError):
                    pass
    except PermissionError as e:
        return A2AResult(task_id=task.task_id, status="error", error=f"Permission denied: {e}")

    large_files.sort(key=lambda x: x["size_mb"], reverse=True)
    top = large_files[:max_results]
    total_mb = sum(f["size_mb"] for f in top)

    summary = await ollama_chat(
        prompt=f"Found {len(top)} large files in {directory}. Top files:\n{top[:5]}\nTotal size of top {len(top)}: {total_mb:.0f} MB. Summarize in 2 sentences.",
        system="You are a concise file system analyst."
    )

    return A2AResult(
        task_id=task.task_id,
        status="success",
        data={"files": top, "directory_scanned": directory, "total_mb": total_mb},
        summary=summary
    )


async def list_directory(task: A2ATask) -> A2AResult:
    directory = task.params.get("directory", str(Path.home()))
    p = Path(directory)

    if not p.exists():
        return A2AResult(task_id=task.task_id, status="error", error=f"Directory not found: {directory}")

    items = []
    try:
        for item in sorted(p.iterdir()):
            try:
                stat = item.stat()
                items.append({
                    "name": item.name,
                    "type": "dir" if item.is_dir() else "file",
                    "size_mb": round(stat.st_size / 1e6, 3) if item.is_file() else None
                })
            except (PermissionError, OSError):
                pass
    except PermissionError as e:
        return A2AResult(task_id=task.task_id, status="error", error=str(e))

    return A2AResult(
        task_id=task.task_id,
        status="success",
        data={"directory": directory, "items": items, "count": len(items)},
        summary=f"Listed {len(items)} items in {directory}."
    )


async def delete_file(task: A2ATask) -> A2AResult:
    """DESTRUCTIVE — planner must set requires_approval=True before dispatching."""
    file_path = task.params.get("path")
    if not file_path:
        return A2AResult(task_id=task.task_id, status="error", error="No path provided")

    p = Path(file_path)
    if not p.exists():
        return A2AResult(task_id=task.task_id, status="error", error=f"File not found: {file_path}")

    size_mb = round(p.stat().st_size / 1e6, 2)
    p.unlink()

    return A2AResult(
        task_id=task.task_id,
        status="success",
        data={"deleted": file_path, "freed_mb": size_mb},
        summary=f"Deleted '{p.name}' ({size_mb} MB). Space freed."
    )
