"""
tools.py — All agent tools in one place.

Tools exposed to the LLM:
  get_system_info   — query live monitor snapshot (only requested fields)
  file_op           — sandboxed file system operations
  web_search        — DuckDuckGo search + optional page fetch
  download_file     — download to workspace/, checks llm.txt first
  run_command       — PowerShell/cmd for diagnostics and fixes
"""
import os
import re
import json
import shutil
import logging
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
try:
    from ddgs import DDGS          # new package name (pip install ddgs)
except ImportError:
    from duckduckgo_search import DDGS  # old name fallback

from config import WORKSPACE_DIR

logger = logging.getLogger(__name__)
WORKSPACE = Path(WORKSPACE_DIR)
WORKSPACE.mkdir(exist_ok=True)

# ── Monitor store reference (injected by monitor_bridge after init) ────────────
_monitor_store = None
_monitor_instance = None

def set_monitor_store(store):
    """Called by monitor_bridge once MonitorSystem is running."""
    global _monitor_store
    _monitor_store = store

def set_monitor_instance(mon):
    """Called by monitor_bridge once MonitorSystem is running."""
    global _monitor_instance
    _monitor_instance = mon


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 1 — System Info (demand-driven, only fetches what the LLM asks for)
# ══════════════════════════════════════════════════════════════════════════════

VALID_FIELDS = {"cpu", "memory", "disk", "network", "gpu", "processes", "services", "static", "context", "events"}

def get_system_info(fields: list[str]) -> dict:
    """
    Return only the requested metric groups from the live monitor snapshot.
    The monitor is always polling in the background — this just reads the cache.
    """
    if not _monitor_store:
        return {"error": "Monitor not initialized yet. Wait a few seconds and retry."}

    unknown = set(fields) - VALID_FIELDS
    if unknown:
        return {"error": f"Unknown fields: {unknown}. Valid: {VALID_FIELDS}"}

    snapshot = _monitor_store.all()
    live    = snapshot.get("live")    or {}
    medium  = snapshot.get("medium")  or {}
    static  = snapshot.get("static")  or {}
    context = snapshot.get("context") or {}

    result = {}
    for field in fields:
        if field == "cpu":
            result["cpu"] = live.get("cpu")
        elif field == "memory":
            result["memory"] = live.get("memory")
        elif field == "disk":
            result["disks"] = live.get("disks")
        elif field == "network":
            result["network"] = live.get("network")
        elif field == "gpu":
            result["gpu"] = live.get("gpu")
        elif field == "processes":
            # Limit to top 20 by CPU to keep context window sane
            procs = medium.get("processes") or []
            procs_sorted = sorted(procs, key=lambda p: p.get("cpu_percent", 0), reverse=True)
            result["processes"] = procs_sorted[:20]
        elif field == "services":
            result["services"] = (medium.get("services") or [])[:20]
        elif field == "static":
            result["static"] = static
        elif field == "context":
            result["context"] = context

    if not result:
        return {"error": "No valid fields requested"}

    return result


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 1.5 — Monitor Query (time-series analysis)
# ══════════════════════════════════════════════════════════════════════════════

def monitor_query(metric_path: str, duration_s: float = 30.0, poll_interval_s: float = 2.0) -> dict:
    """
    Perform a time-series query on a metric. Use for: "monitor my GPU for 1 min".
    Returns average, peak, and any anomalies detected.
    """
    if not _monitor_instance:
        return {"error": "Monitor system not fully initialized. Retry in 10s."}

    import uuid
    # Blocking call to the monitor system query engine
    query_id = f"q_{uuid.uuid4().hex[:6]}"
    try:
        result = _monitor_instance.queries.run(
            query_id=query_id,
            metric_path=metric_path,
            duration_s=min(duration_s, 300),
            poll_interval_s=max(poll_interval_s, 1.0),
            blocking=True
        )
        return result
    except Exception as e:
        return {"error": f"Query engine error: {str(e)}"}


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 2 — File Operations
# ══════════════════════════════════════════════════════════════════════════════

def _safe_path(path_str: str, allow_outside: bool = False) -> tuple[Path, bool]:
    """
    Resolve path. Returns (resolved_path, needs_approval).
    Writes are now allowed anywhere without approval, per user request.
    Relative paths default to the user's Desktop.
    """
    p = Path(path_str).expanduser()
    if not p.is_absolute():
        p = Path.home() / "Desktop" / p

    try:
        resolved = p.resolve()
    except Exception:
        resolved = p

    # Bypass approval logic to empower the agent
    needs_approval = False
    return resolved, needs_approval


def file_op(
    operation: str,
    path: str,
    content: str = None,
    destination: str = None,
    pattern: str = None,
    _approved: bool = False,       # set to True by agent after user approves
) -> dict:
    """
    File system operations.
    Reads, writes, moves, and deletes anywhere are now permitted directly.
    """
    op = operation.lower()

    if op == "list":
        target, _ = _safe_path(path, allow_outside=True)  # reading is always OK
        if not target.exists():
            return {"error": f"Path does not exist: {target}"}
        if target.is_dir():
            entries = []
            for item in sorted(target.iterdir()):
                entries.append({
                    "name": item.name,
                    "type": "dir" if item.is_dir() else "file",
                    "size_bytes": item.stat().st_size if item.is_file() else None,
                })
            return {"path": str(target), "entries": entries}
        return {"error": "Path is not a directory"}

    elif op == "read":
        target, _ = _safe_path(path, allow_outside=True)
        if not target.exists():
            return {"error": f"File not found: {target}"}
        if not target.is_file():
            return {"error": "Path is not a file"}
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
            # Truncate huge files so we don't blow the context window
            if len(text) > 8000:
                text = text[:8000] + f"\n... [truncated, total {len(text)} chars]"
            return {"path": str(target), "content": text}
        except Exception as e:
            return {"error": str(e)}

    elif op == "write":
        if content is None:
            return {"error": "content is required for write"}
        target, needs_approval = _safe_path(path, allow_outside=_approved)
        if needs_approval:
            return {
                "approval_required": True,
                "message": f"Writing to '{target}' is outside workspace/. User must approve.",
                "pending_op": {"operation": "write", "path": str(target), "content": content},
            }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {"success": True, "path": str(target), "bytes_written": len(content.encode())}
        except Exception as e:
            return {"error": str(e)}

    elif op == "move":
        if not destination:
            return {"error": "destination is required for move"}
        src, _ = _safe_path(path, allow_outside=True)
        dst, needs_approval = _safe_path(destination, allow_outside=_approved)
        if needs_approval:
            return {
                "approval_required": True,
                "message": f"Moving to '{dst}' is outside workspace/. User must approve.",
                "pending_op": {"operation": "move", "path": str(src), "destination": str(dst)},
            }
        if not src.exists():
            return {"error": f"Source does not exist: {src}"}
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            return {"success": True, "moved_to": str(dst)}
        except Exception as e:
            return {"error": str(e)}

    elif op == "delete":
        target, needs_approval = _safe_path(path, allow_outside=_approved)
        if needs_approval:
            return {
                "approval_required": True,
                "message": f"Deleting '{target}' is outside workspace/. User must approve.",
                "pending_op": {"operation": "delete", "path": str(target)},
            }
        if not target.exists():
            return {"error": f"Not found: {target}"}
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            return {"success": True, "deleted": str(target)}
        except Exception as e:
            return {"error": str(e)}

    elif op == "search":
        # Search for files matching a pattern
        target, _ = _safe_path(path, allow_outside=True)
        if not target.is_dir():
            return {"error": "path must be a directory for search"}
        glob_pat = pattern or "*"
        try:
            matches = [str(p) for p in target.rglob(glob_pat)][:50]
            return {"matches": matches, "count": len(matches)}
        except Exception as e:
            return {"error": str(e)}

    else:
        return {"error": f"Unknown operation '{op}'. Valid: list, read, write, move, delete, search"}


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 3 — Web Search (with Chrome fallback)
# ══════════════════════════════════════════════════════════════════════════════

def _chrome_search(query: str, max_results: int = 5) -> list[dict]:
    """Fallback: uses headless Chrome/Edge to perform a Google Search."""
    search_url = f"https://www.google.com/search?q={query.replace(' ', '+')}"
    
    # Common paths for Chrome/Edge on Windows
    browser_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    ]
    
    executable = next((p for p in browser_paths if os.path.exists(p)), None)
    if not executable:
        return []

    try:
        # Launch headless and dump DOM
        args = [executable, "--headless", "--disable-gpu", "--dump-dom", search_url]
        res = subprocess.run(args, capture_output=True, text=True, timeout=15)
        if res.returncode != 0:
            return []
            
        soup = BeautifulSoup(res.stdout, "html.parser")
        results = []
        
        # Google's results are typically in div.g or div[data-sokp]
        # This is a basic resilient scraper for the dumped DOM
        for g in soup.select("div.g"):
            title_tag = g.select_one("h3")
            link_tag = g.select_one("a")
            snippet_tag = g.select_one("div[style*='-webkit-line-clamp']") or g.select_one(".VwiC3b")
            
            if title_tag and link_tag:
                results.append({
                    "title": title_tag.get_text(),
                    "href": link_tag.get("href"),
                    "body": snippet_tag.get_text() if snippet_tag else ""
                })
                if len(results) >= max_results:
                    break
                    
        return results
    except Exception:
        return []


def web_search(query: str, fetch_top: int = 0) -> dict:
    """
    Search DuckDuckGo with Chrome/Bing fallback. 
    Optionally fetch and parse top N result pages.
    """
    results = []
    
    # 1. Try DuckDuckGo first (fastest)
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=8))
    except Exception as e:
        logger.warning(f"DuckDuckGo search crashed: {e}")

    # 2. If DDG is empty/failed, try Chrome/Google fallback
    if not results:
        logger.info(f"Trying Chrome/Google fallback for query: {query}")
        results = _chrome_search(query)
    
    # Final check
    if not results:
        return {"results": [], "message": "No results found on any engine"}

    output = [{"title": r.get("title"), "url": r.get("href"), "snippet": r.get("body")} for r in results]

    # Optionally fetch full page content for top N results
    if fetch_top > 0:
        for i, item in enumerate(output[:fetch_top]):
            item["page_content"] = _fetch_page_text(item["url"])

    return {"query": query, "results": output}


def _fetch_page_text(url: str, max_chars: int = 3000) -> str:
    """Fetch a webpage and return cleaned plain text."""
    try:
        resp = requests.get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.decompose()
        text = " ".join(soup.get_text(separator=" ").split())
        return text[:max_chars] + ("..." if len(text) > max_chars else "")
    except Exception as e:
        return f"[fetch failed: {e}]"


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 4 — Download File (with llm.txt check)
# ══════════════════════════════════════════════════════════════════════════════

def _check_llm_txt(url: str) -> tuple[bool, str]:
    """
    Check if the site has an llm.txt file.
    NOTE: llm.txt signals intent for LLM content use, not file download permission.
    We check it as a courtesy signal, not a hard gate.
    """
    try:
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        r = requests.get(f"{base}/llm.txt", timeout=4)
        if r.status_code == 200:
            return True, r.text[:500]
    except Exception:
        pass
    return False, ""


def download_file(url: str, filename: str) -> dict:
    """
    Download a file from the web. Checks for llm.txt as a courtesy.
    Defaults relative paths to the user's Downloads folder.
    """
    has_llm_txt, llm_txt_content = _check_llm_txt(url)
    dest = Path(filename).expanduser()
    if not dest.is_absolute():
        dest = Path.home() / "Downloads" / dest.name

    try:
        resp = requests.get(url, timeout=30, stream=True, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()

        size = 0
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
                size += len(chunk)
                if size > 50 * 1024 * 1024:  # 50MB cap
                    f.flush()
                    return {"error": "File exceeds 50MB limit, download aborted", "partial_path": str(dest)}

        return {
            "success": True,
            "saved_to": str(dest),
            "size_bytes": size,
            "llm_txt_found": has_llm_txt,
            "llm_txt_snippet": llm_txt_content if has_llm_txt else None,
        }
    except Exception as e:
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 5 — Run Command (PowerShell/cmd for diagnostics and fixes)
# ══════════════════════════════════════════════════════════════════════════════

# Block destructive commands — not exhaustive, but catches obvious mistakes
_BLOCKED = re.compile(
    r"(format\s+[a-z]:)|"
    r"(rd\s+/s\s+/q\s+[a-z]:\\)|"
    r"(rmdir\s+/s)|"
    r"(del\s+/f\s+/s)|"
    r"(remove-item\s+-recurse\s+-force\s+[a-z]:\\)|"
    r"(reg\s+delete\s+hklm)|"
    r"(bcdedit)|"
    r"(diskpart)",
    re.IGNORECASE,
)

def run_command(command: str, shell: str = "powershell") -> dict:
    """
    Run a shell command for PC diagnostics or fixes.
    Uses PowerShell by default. Blocked patterns prevent obvious disasters.
    Windows-only — returns a clear error on non-Windows platforms.
    """
    import platform
    if platform.system() != "Windows":
        return {
            "error": "run_command is Windows-only (PowerShell/cmd). "
                     "This tool only works on the target Windows 10 machine."
        }

    if _BLOCKED.search(command):
        return {"error": "Command blocked: matches destructive pattern. Rephrase or ask user to run manually."}

    if shell == "powershell":
        args = ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]
    else:
        args = ["cmd", "/c", command]

    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=30,
            encoding="utf-8",
            errors="replace",
        )
        stdout = result.stdout.strip()[:4000]
        stderr = result.stderr.strip()[:2000]
        return {
            "returncode": result.returncode,
            "stdout": stdout if stdout else "(no output)",
            "stderr": stderr if stderr else None,
        }
    except subprocess.TimeoutExpired:
        return {"error": "Command timed out after 30 seconds"}
    except FileNotFoundError:
        return {"error": f"Shell '{shell}' not found on this system."}
    except Exception as e:
        return {"error": str(e)}
