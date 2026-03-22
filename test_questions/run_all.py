"""
Master runner — execute all manual plans sequentially.
Skips Q4 (browser) and shows stub for Q6 (VPN download).
Run: python manual_plans/run_all.py
Or pick one: python manual_plans/run_all.py q1
"""
import asyncio, sys, os, importlib, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

PLANS = {
    "q1": ("Q1 — Pre-gaming system check",      "manual_plans.q1_system_gaming"),
    "q2": ("Q2 — Project folder scan",          "manual_plans.q2_project_scan"),
    "q3": ("Q3 — Large files + Downloads",      "manual_plans.q3_large_files_cleanup"),
    "q4": ("Q4 — Browser control [STUB]",       "manual_plans.q4_browser_stub"),
    "q5": ("Q5 — CSV analysis",                 "manual_plans.q5_csv_analysis"),
    "q6": ("Q6 — VPN search+compare [partial]", "manual_plans.q6_vpn_stub"),
    "q7": ("Q7 — Notes dedup + grouping",       "manual_plans.q7_notes_dedup"),
    "q8": ("Q8 — AI readiness check",           "manual_plans.q8_ai_readiness"),
}


async def run_plan(key: str):
    name, module_path = PLANS[key]
    print(f"\n{'='*60}")
    print(f"  RUNNING {key.upper()}: {name}")
    print(f"{'='*60}\n")
    try:
        mod = importlib.import_module(module_path)
        if hasattr(mod, "main"):
            await mod.main()
        else:
            # module runs at import time (stubs)
            pass
    except SystemExit:
        pass
    except Exception as e:
        print(f"\n  ERROR in {key}: {e}\n")
    time.sleep(0.5)


async def main():
    if len(sys.argv) > 1:
        # Run single plan: python run_all.py q1
        key = sys.argv[1].lower()
        if key not in PLANS:
            print(f"Unknown plan '{key}'. Options: {list(PLANS.keys())}")
            return
        await run_plan(key)
    else:
        # Run all
        print("=" * 60)
        print("  PC Assistant — Manual Plan Runner")
        print("  Runs all 8 queries against workers directly")
        print("  (no Gemini/planner API calls)")
        print("=" * 60)
        print("\nAvailable plans:")
        for k, (name, _) in PLANS.items():
            print(f"  [{k}] {name}")

        print("\nRun all? Press ENTER, or type a query key (q1-q8) to run one: ", end="")
        choice = input().strip().lower()

        if choice == "":
            for key in PLANS:
                await run_plan(key)
        elif choice in PLANS:
            await run_plan(choice)
        else:
            print(f"Unknown choice '{choice}'")


asyncio.run(main())
