"""
System Worker Agent — port 8001
================================
Handles: list_processes, get_system_stats, kill_process
Uses: psutil (direct) + phi4 (Ollama) for summarization
"""

import psutil
from fastapi import FastAPI
from agents.a2a_protocol import A2ATask, A2AResult
from tools.ollama_client import ollama_chat

app = FastAPI(title="System Worker", version="1.0")


@app.get("/health")
async def health():
    return {"status": "online", "worker": "system", "port": 8001}


@app.post("/execute", response_model=A2AResult)
async def execute(task: A2ATask) -> A2AResult:
    try:
        if task.action == "list_processes":
            return await list_processes(task)
        elif task.action == "get_system_stats":
            return await get_system_stats(task)
        elif task.action == "kill_process":
            return await kill_process(task)
        else:
            return A2AResult(task_id=task.task_id, status="error", error=f"Unknown action: {task.action}")
    except Exception as e:
        return A2AResult(task_id=task.task_id, status="error", error=str(e))


async def list_processes(task: A2ATask) -> A2AResult:
    top_n = task.params.get("top_n", 15)
    sort_by = task.params.get("sort_by", "cpu_percent")

    procs = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent", "status"]):
        try:
            procs.append(p.info)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    procs.sort(key=lambda x: x.get(sort_by, 0) or 0, reverse=True)
    top = procs[:top_n]

    summary = await ollama_chat(
        prompt=f"These are the top {top_n} running processes by {sort_by}:\n{top}\n\nWrite a 2-sentence summary of what's consuming the most resources.",
        system="You are a concise system analyst. Respond in plain English only."
    )

    return A2AResult(
        task_id=task.task_id,
        status="success",
        data={"processes": top, "sort_by": sort_by},
        summary=summary
    )


async def get_system_stats(task: A2ATask) -> A2AResult:
    cpu = psutil.cpu_percent(interval=1)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    stats = {
        "cpu_percent": cpu,
        "ram_total_gb": round(ram.total / 1e9, 2),
        "ram_used_gb": round(ram.used / 1e9, 2),
        "ram_percent": ram.percent,
        "disk_total_gb": round(disk.total / 1e9, 2),
        "disk_used_gb": round(disk.used / 1e9, 2),
        "disk_percent": disk.percent,
    }

    summary = await ollama_chat(
        prompt=f"System stats: {stats}\nWrite a single sentence health summary.",
        system="You are a concise system analyst."
    )

    return A2AResult(task_id=task.task_id, status="success", data=stats, summary=summary)


async def kill_process(task: A2ATask) -> A2AResult:
    pid = task.params.get("pid")
    name = task.params.get("name", "")

    if not pid:
        return A2AResult(task_id=task.task_id, status="error", error="No PID provided")

    try:
        proc = psutil.Process(pid)
        proc_name = proc.name()
        proc.terminate()
        return A2AResult(
            task_id=task.task_id,
            status="success",
            data={"killed_pid": pid, "killed_name": proc_name},
            summary=f"Process '{proc_name}' (PID {pid}) was terminated successfully."
        )
    except psutil.NoSuchProcess:
        return A2AResult(task_id=task.task_id, status="error", error=f"PID {pid} not found")
    except psutil.AccessDenied:
        return A2AResult(task_id=task.task_id, status="error", error=f"Access denied to kill PID {pid}")
