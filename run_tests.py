"""
Test runner with clear per-component output.
Run: python run_tests.py
"""
import subprocess
import sys
import os

TEST_MODULES = [
    ("A2A Protocol Schema",     "tests/test_a2a_protocol.py"),
    ("Ollama Client",           "tests/test_ollama_client.py"),
    ("System Worker",           "tests/test_worker_system.py"),
    ("File Worker",             "tests/test_worker_files.py"),
    ("Web Worker",              "tests/test_worker_web.py"),
    ("Planner (Gemini mocked)", "tests/test_planner.py"),
    ("Connectivity / A2A HTTP", "tests/test_connectivity.py"),
]

print("=" * 60)
print("  PC Assistant — Test Suite")
print("=" * 60)

results = []
for name, path in TEST_MODULES:
    print(f"\n▶ {name}")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", path, "-v", "--tb=short", "--no-header"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        capture_output=False
    )
    results.append((name, result.returncode))

print("\n" + "=" * 60)
print("  SUMMARY")
print("=" * 60)
all_passed = True
for name, code in results:
    icon = "✅" if code == 0 else "❌"
    print(f"  {icon}  {name}")
    if code != 0:
        all_passed = False

print()
if all_passed:
    print("  All tests passed. Ready to run.")
else:
    print("  Some tests failed. Fix errors above before running the app.")
sys.exit(0 if all_passed else 1)
