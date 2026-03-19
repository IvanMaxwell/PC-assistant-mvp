"""
Web Worker Agent — port 8003
==============================
Handles: search_and_summarize, fetch_and_summarize, download_file
Uses: httpx + BeautifulSoup + phi4 (Ollama)
SAFETY: download_file always requires requires_approval=True
"""

import httpx
from pathlib import Path
from fastapi import FastAPI
from bs4 import BeautifulSoup
from agents.a2a_protocol import A2ATask, A2AResult
from tools.ollama_client import ollama_chat

app = FastAPI(title="Web Worker", version="1.0")

SEARCH_URL = "https://html.duckduckgo.com/html/"
DOWNLOAD_DIR = Path.home() / "Downloads" / "pc_assistant_downloads"


@app.get("/health")
async def health():
    return {"status": "online", "worker": "web", "port": 8003}


@app.post("/execute", response_model=A2AResult)
async def execute(task: A2ATask) -> A2AResult:
    try:
        if task.action == "search_and_summarize":
            return await search_and_summarize(task)
        elif task.action == "fetch_and_summarize":
            return await fetch_and_summarize(task)
        elif task.action == "download_file":
            return await download_file(task)
        else:
            return A2AResult(task_id=task.task_id, status="error", error=f"Unknown action: {task.action}")
    except Exception as e:
        return A2AResult(task_id=task.task_id, status="error", error=str(e))


async def search_and_summarize(task: A2ATask) -> A2AResult:
    query = task.params.get("query", "")
    max_results = task.params.get("max_results", 5)

    if not query:
        return A2AResult(task_id=task.task_id, status="error", error="No query provided")

    headers = {"User-Agent": "Mozilla/5.0 (compatible; PCAssistant/1.0)"}

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.post(SEARCH_URL, data={"q": query}, headers=headers)
            resp.raise_for_status()
    except Exception as e:
        return A2AResult(task_id=task.task_id, status="error", error=f"Search failed: {e}")

    soup = BeautifulSoup(resp.text, "html.parser")
    results = []
    for r in soup.select(".result")[:max_results]:
        title_el = r.select_one(".result__title")
        snippet_el = r.select_one(".result__snippet")
        url_el = r.select_one(".result__url")
        if title_el:
            results.append({
                "title": title_el.get_text(strip=True),
                "snippet": snippet_el.get_text(strip=True) if snippet_el else "",
                "url": url_el.get_text(strip=True) if url_el else ""
            })

    if not results:
        return A2AResult(task_id=task.task_id, status="error", error="No results found")

    summary = await ollama_chat(
        prompt=f"Search query: '{query}'\n\nResults:\n{results}\n\nWrite a 3-5 sentence summary answering the query from these results.",
        system="You are a concise research assistant. Synthesize search results into a clear answer."
    )

    return A2AResult(
        task_id=task.task_id,
        status="success",
        data={"query": query, "results": results},
        summary=summary
    )


async def fetch_and_summarize(task: A2ATask) -> A2AResult:
    url = task.params.get("url", "")
    if not url:
        return A2AResult(task_id=task.task_id, status="error", error="No URL provided")

    headers = {"User-Agent": "Mozilla/5.0 (compatible; PCAssistant/1.0)"}
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
    except Exception as e:
        return A2AResult(task_id=task.task_id, status="error", error=f"Fetch failed: {e}")

    soup = BeautifulSoup(resp.text, "html.parser")
    # Remove script/style noise
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    text = soup.get_text(separator="\n", strip=True)
    text = text[:3000]  # Limit to avoid Ollama context overflow

    summary = await ollama_chat(
        prompt=f"URL: {url}\n\nPage content (truncated):\n{text}\n\nSummarize the key information in 4-6 sentences.",
        system="You are a concise web content summarizer."
    )

    return A2AResult(
        task_id=task.task_id,
        status="success",
        data={"url": url, "chars_fetched": len(text)},
        summary=summary
    )


async def download_file(task: A2ATask) -> A2AResult:
    """DESTRUCTIVE (writes to disk) — requires_approval=True must be set by planner."""
    url = task.params.get("url", "")
    filename = task.params.get("filename", url.split("/")[-1] or "downloaded_file")

    if not url:
        return A2AResult(task_id=task.task_id, status="error", error="No URL provided")

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = DOWNLOAD_DIR / filename

    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with open(dest, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=8192):
                        f.write(chunk)
    except Exception as e:
        return A2AResult(task_id=task.task_id, status="error", error=f"Download failed: {e}")

    size_mb = round(dest.stat().st_size / 1e6, 2)
    return A2AResult(
        task_id=task.task_id,
        status="success",
        data={"saved_to": str(dest), "size_mb": size_mb},
        summary=f"Downloaded '{filename}' ({size_mb} MB) to {dest}"
    )
