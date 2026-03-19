"""
Q2 — Scan project folder, classify files, propose cleaner structure
Plan: list_directory → walk tree → phi4 analyses structure
No Gemini API calls.
"""
import asyncio, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import httpx
from pathlib import Path
from agents.a2a_protocol import A2ATask, A2AResult
from tools.ollama_client import ollama_chat

FILES_WORKER = "http://localhost:8002"

# Classification map by extension
CATEGORIES = {
    "code":    {".py", ".js", ".ts", ".java", ".cpp", ".c", ".cs", ".go", ".rs", ".html", ".css", ".jsx", ".tsx"},
    "data":    {".csv", ".json", ".xml", ".xlsx", ".parquet", ".db", ".sqlite"},
    "notes":   {".md", ".txt", ".rst", ".docx", ".pdf"},
    "config":  {".env", ".ini", ".cfg", ".toml", ".yaml", ".yml"},
    "junk":    {".log", ".tmp", ".cache", ".pyc", ".DS_Store", ".bak"},
    "media":   {".png", ".jpg", ".jpeg", ".gif", ".mp4", ".mp3", ".svg"},
}


def classify_file(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    for cat, exts in CATEGORIES.items():
        if ext in exts:
            return cat
    return "other"


def walk_project(root: str) -> dict:
    """Walk directory, skip hidden and venv folders, return categorized file list."""
    skip_dirs = {"__pycache__", ".git", "venv", "env", ".venv", "node_modules", ".mypy_cache"}
    tree = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
        rel = os.path.relpath(dirpath, root)
        for f in files:
            cat = classify_file(f)
            full = os.path.join(dirpath, f)
            try:
                size_kb = round(os.path.getsize(full) / 1024, 1)
            except OSError:
                size_kb = 0
            tree.setdefault(cat, []).append({
                "file": f,
                "rel_path": os.path.join(rel, f),
                "size_kb": size_kb
            })
    return tree


async def main():
    # Default: scan the pc_assistant project itself
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

    print("=" * 55)
    print("  Q2 — Project Folder Scanner  [no Gemini]")
    print(f"  Scanning: {project_root}")
    print("=" * 55)

    # Step 1: walk and classify locally
    print("\n[1/2] Scanning and classifying files...")
    tree = walk_project(project_root)

    total = sum(len(v) for v in tree.values())
    print(f"  Found {total} files across {len(tree)} categories:\n")
    for cat, files in sorted(tree.items()):
        total_kb = sum(f["size_kb"] for f in files)
        print(f"  [{cat.upper():8}] {len(files):>3} files   {total_kb:.0f} KB")
        for f in files[:4]:
            print(f"           {f['rel_path']}")
        if len(files) > 4:
            print(f"           ... and {len(files)-4} more")

    # Step 2: phi4 structural analysis
    print("\n[2/2] phi4 analysing project structure...")
    summary_for_phi4 = ""
    for cat, files in tree.items():
        summary_for_phi4 += f"\n{cat.upper()}: {[f['rel_path'] for f in files]}"

    analysis = await ollama_chat(
        prompt=(
            f"Project at: {project_root}\n"
            f"File inventory:\n{summary_for_phi4}\n\n"
            "Answer these 3 questions:\n"
            "1. Where does execution likely start? (entry point)\n"
            "2. What looks unfinished or inconsistent?\n"
            "3. Propose a cleaner folder structure for this project.\n"
            "Be specific, reference actual filenames."
        ),
        system="You are a senior software engineer reviewing a student's final year project."
    )

    print("\n" + "─" * 55)
    print("  phi4 Structural Analysis:")
    print("─" * 55)
    print(analysis)
    print("─" * 55)

    junk = tree.get("junk", [])
    if junk:
        print(f"\n  Junk files found ({len(junk)}):")
        for f in junk:
            print(f"    {f['rel_path']}  ({f['size_kb']} KB)")
        ans = input("\n  Delete all junk files? [y/N]: ").strip().lower()
        if ans == "y":
            for f in junk:
                full = os.path.join(project_root, f["rel_path"])
                try:
                    os.remove(full)
                    print(f"  ✓ Deleted {f['file']}")
                except Exception as e:
                    print(f"  ✗ {f['file']}: {e}")
        else:
            print("  Skipped. No files deleted.")
    print()


asyncio.run(main())