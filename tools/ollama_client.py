"""
Ollama local LLM client
========================
Used by worker agents for lightweight reasoning tasks.
Falls back gracefully if Ollama is offline.
"""

import httpx
import json
from config import OLLAMA_BASE_URL, OLLAMA_MODEL


async def ollama_chat(prompt: str, system: str = "", model: str = None) -> str:
    """Send a prompt to local Ollama model. Returns text response."""
    model = model or OLLAMA_MODEL
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"temperature": 0.2}
    }

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data["message"]["content"].strip()
    except httpx.ConnectError:
        return "[Ollama offline — using raw data without LLM summarization]"
    except Exception as e:
        return f"[Ollama error: {e}]"


async def check_ollama_health() -> dict:
    """Check if Ollama is running and model is available."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
            model_available = any(OLLAMA_MODEL in m for m in models)
            return {
                "online": True,
                "models": models,
                "target_model_available": model_available,
                "target_model": OLLAMA_MODEL
            }
    except Exception as e:
        return {"online": False, "error": str(e)}
