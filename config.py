# config.py — tweak these to match your setup
OLLAMA_URL = "http://localhost:11434"
MODEL = "phi4-mini:latest"          # switch to qwen2.5vl:7b if phi4 is slow
WORKSPACE_DIR = "workspace"    # all file writes go here by default
MAX_TOOL_ITERATIONS = 6        # max tool-call rounds before agent stops
MAX_HISTORY = 16               # messages kept in context window
T1_INTERVAL = 5.0              # monitor tier-1 poll interval (seconds)
T2_INTERVAL = 30.0             # monitor tier-2 poll interval (seconds)

# Monitor alert thresholds — these auto-trigger the agent
CPU_ALERT_THRESHOLD    = 85    # %
GPU_ALERT_THRESHOLD    = 85    # %
MEMORY_ALERT_THRESHOLD = 13.0  # GB
