"""
Q1 — System usage check, identify what to close before gaming
Plan: get_system_stats → list_processes (by memory) → phi4 classifies → approval gate
No Gemini API calls.
"""
import asyncio, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import httpx
from agents.a2a_protocol import A2ATask, A2AResult
from tools.ollama_client import ollama_chat

SYSTEM_WORKER = "http://localhost:8001"

SAFE_TO_CLOSE = {
    "discord.exe", "spotify.exe", "slack.exe", "teams.exe", "onedrive.exe",
    "dropbox.exe", "skype.exe", "zoom.exe", "chrome.exe", "msedge.exe",
    "firefox.exe", "opera.exe", "steam.exe", "epicgameslauncher.exe",
    "adobeupdateservice.exe", "acrobat.exe", "googleupdate.exe",
    "microsoftedgeupdate.exe", "searchindexer.exe",
}

NEVER_CLOSE = {
    "system", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
    "services.exe", "lsass.exe", "svchost.exe", "explorer.exe",
    "taskmgr.exe", "python.exe", "pythonw.exe", "cmd.exe", "powershell.exe",
}


async def call_worker(action: str, params: dict) -> A2AResult:
    task = A2ATask(task_type="system", action=action, params=params)
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{SYSTEM_WORKER}/execute", json=task.model_dump())
        return A2AResult(**resp.json())


async def main():
    print("=" * 55)
    print("  Q1 — Pre-Gaming System Check  [no Gemini]")
    print("=" * 55)

    # Step 1: system stats
    print("\n[1/3] Fetching system stats...")
    stats = await call_worker("get_system_stats", {})
    if stats.status == "error":
        print(f"  ERROR: {stats.error}"); return
    s = stats.data
    print(f"  CPU : {s['cpu_percent']}%")
    print(f"  RAM : {s['ram_used_gb']}GB / {s['ram_total_gb']}GB ({s['ram_percent']}%)")
    print(f"  Disk: {s['disk_used_gb']}GB / {s['disk_total_gb']}GB ({s['disk_percent']}%)")

    # Step 2: top processes by memory
    print("\n[2/3] Fetching top 30 processes by memory...")
    proc_result = await call_worker("list_processes", {"top_n": 30, "sort_by": "memory_percent"})
    if proc_result.status == "error":
        print(f"  ERROR: {proc_result.error}"); return
    processes = proc_result.data["processes"]

    # Step 3: phi4 analysis
    print("\n[3/3] phi4 classifying processes (local, no API cost)...")
    proc_text = "\n".join(
        f"PID {p['pid']:>6}  {p['name']:<35} RAM:{p.get('memory_percent',0):.1f}%"
        for p in processes
    )
    analysis = await ollama_chat(
        prompt=(
            f"Running processes sorted by RAM:\n{proc_text}\n\n"
            "Classify each as SAFE (close before gaming), RISKY (close with caution), "
            "or KEEP (system critical). Show as a table, then give 3 sentences of gaming advice."
        ),
        system="You are a Windows PC optimization expert. Be direct and practical."
    )

    print("\n" + "─" * 55)
    print(analysis)
    print("─" * 55)

    # Local safe-to-close list
    closeable = [
        p for p in processes
        if p["name"].lower() in SAFE_TO_CLOSE
        and p["name"].lower() not in NEVER_CLOSE
        and (p.get("memory_percent") or 0) > 0.1
    ]

    if not closeable:
        print("\n  No known safe-to-close apps found running."); return

    print(f"\n  Found {len(closeable)} app(s) safe to close:")
    for p in closeable:
        print(f"    PID {p['pid']}  {p['name']}  RAM:{p.get('memory_percent',0):.1f}%")

    answer = input("\n  Close all of them? [y/N]: ").strip().lower()
    if answer != "y":
        print("  Skipped. Nothing closed."); return

    for p in closeable:
        r = await call_worker("kill_process", {"pid": p["pid"]})
        icon = "✓" if r.status == "success" else "✗"
        print(f"  {icon}  {p['name']} — {r.summary or r.error}")

    print("\n  Done. Ready for gaming.\n")


asyncio.run(main())