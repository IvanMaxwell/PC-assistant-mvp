"""
Live test: confirms phi4 is reachable and responding via Ollama.
Run this standalone: python tests/test_phi4_live.py
"""
import asyncio
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from tools.ollama_client import ollama_chat, check_ollama_health


async def main():
    print("=" * 45)
    print("  phi4 Live Connectivity Test")
    print("=" * 45)

    # Step 1: health check
    print("\n[1] Checking Ollama server...")
    health = await check_ollama_health()
    if not health["online"]:
        print(f"  ✗ Ollama is OFFLINE — {health.get('error')}")
        print("    Fix: check system tray, or run `ollama serve`")
        sys.exit(1)
    print(f"  ✓ Ollama online")

    # Step 2: model available?
    print("\n[2] Checking phi4 model...")
    if not health["target_model_available"]:
        print(f"  ✗ phi4 not found. Available: {health['models']}")
        print("    Fix: run `ollama pull phi4`")
        sys.exit(1)
    print(f"  ✓ phi4 available")

    # Step 3: actual inference
    print("\n[3] Sending test prompt to phi4...")
    response = await ollama_chat(
        prompt="Reply with exactly: ONLINE",
        system="You are a test agent. Follow instructions exactly."
    )
    print(f"  Response: '{response}'")

    if "offline" in response.lower() or "error" in response.lower():
        print("  ✗ phi4 returned an error response")
        sys.exit(1)

    print("  ✓ phi4 is responding")
    print("\n  All checks passed. Local model is working.\n")


asyncio.run(main())
