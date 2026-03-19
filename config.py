import os
from dotenv import load_dotenv

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "phi4")

WORKER_URLS = {
    "system":  os.getenv("WORKER_URL_SYSTEM",  "http://localhost:8001"),
    "files":   os.getenv("WORKER_URL_FILES",   "http://localhost:8002"),
    "web":     os.getenv("WORKER_URL_WEB",     "http://localhost:8003"),
}

PLANNER_PORT = int(os.getenv("PLANNER_PORT", 8000))
