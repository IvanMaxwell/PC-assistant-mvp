"""
Starts all 3 worker agents as subprocesses on Windows.
Run this FIRST, then run main.py.
"""
import subprocess
import sys
import time
import os

WORKERS = [
    {"name": "System Worker",  "module": "agents.worker_system", "port": 8001},
    {"name": "File Worker",    "module": "agents.worker_files",  "port": 8002},
    {"name": "Web Worker",     "module": "agents.worker_web",    "port": 8003},
]

procs = []

print("=" * 50)
print("  PC Assistant — Starting Workers")
print("=" * 50)

for w in WORKERS:
    cmd = [
        sys.executable, "-m", "uvicorn",
        f"{w['module']}:app",
        "--host", "0.0.0.0",
        "--port", str(w["port"]),
        "--log-level", "warning"
    ]
    proc = subprocess.Popen(cmd, cwd=os.path.dirname(os.path.abspath(__file__)))
    procs.append(proc)
    print(f"  ✓ {w['name']} started on port {w['port']} (PID {proc.pid})")
    time.sleep(0.5)

print("\n  All workers running. Press Ctrl+C to stop all.\n")

try:
    while True:
        time.sleep(1)
        for i, proc in enumerate(procs):
            if proc.poll() is not None:
                w = WORKERS[i]
                print(f"  ⚠ {w['name']} died (exit {proc.returncode}), restarting...")
                cmd = [
                    sys.executable, "-m", "uvicorn",
                    f"{w['module']}:app",
                    "--host", "0.0.0.0",
                    "--port", str(w["port"]),
                    "--log-level", "warning"
                ]
                procs[i] = subprocess.Popen(cmd, cwd=os.path.dirname(os.path.abspath(__file__)))
except KeyboardInterrupt:
    print("\n  Stopping all workers...")
    for proc in procs:
        proc.terminate()
    print("  Done.")
