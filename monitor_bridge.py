"""
monitor_bridge.py — Wires your existing MonitorSystem + EventNotifier to the agent.

Design notes:
  - engine.py (async 3-tier loop) and monitor.py (thread-based MonitorSystem) do the
    same job differently. We use monitor.py because it already has EventNotifier,
    ContextTracker, and callback hooks. engine.py is not used here.
  - delta.py's compute_delta() is available if you want diff-only snapshots, but
    the MonitorSystem already has a complete snapshot store so we read that directly.
  - MonitorSystem uses daemon threads, so it won't block FastAPI shutdown.
  - Events from the notifier are put into an asyncio.Queue via call_soon_threadsafe
    so they can safely cross the thread→async boundary.
"""

import asyncio
import logging
import threading
from typing import Optional

import config
import tools

log = logging.getLogger("monitor_bridge")


class MonitorBridge:
    """
    Starts MonitorSystem + EventNotifier in a background thread.
    Pushes events into `event_queue` (an asyncio.Queue) for the FastAPI app.
    Exposes `store` so tools.py can read live snapshots.
    """

    def __init__(self, event_queue: asyncio.Queue):
        self._event_queue = event_queue
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._mon = None
        self._notifier = None
        self._started = False

    # ── Start (call once from FastAPI lifespan) ────────────────────────────────

    def start(self) -> None:
        """
        Capture the running asyncio event loop, then launch the monitor
        in a daemon thread so it doesn't block the async loop.
        """
        self._loop = asyncio.get_event_loop()
        t = threading.Thread(target=self._run_monitor, daemon=True, name="monitor-bridge")
        t.start()

    def stop(self) -> None:
        if self._mon:
            try:
                self._mon.stop()
            except Exception as e:
                log.error(f"Monitor stop error: {e}")

    # ── Monitor thread entry point ─────────────────────────────────────────────

    def _run_monitor(self) -> None:
        try:
            # Import here to avoid loading WMI/win32 at module import time
            from monitor import MonitorSystem
            from event_detection_notifier import EventNotifier

            self._mon = MonitorSystem(
                t1_interval=config.T1_INTERVAL,
                t2_interval=config.T2_INTERVAL,
                enable_chrome=False,
            )

            # Inject the store and instance into tools.py
            tools.set_monitor_store(self._mon.store)
            tools.set_monitor_instance(self._mon)

            # Set up event notifier with default alert rules
            self._notifier = EventNotifier(self._mon)
            self._notifier.add_cpu_alert(threshold=config.CPU_ALERT_THRESHOLD)
            self._notifier.add_gpu_alert(threshold=config.GPU_ALERT_THRESHOLD)
            self._notifier.add_memory_alert(threshold_gb=config.MEMORY_ALERT_THRESHOLD)

            # Route notifier events → asyncio queue
            self._notifier.on_event(self._on_notifier_event)
            self._notifier.start()

            self._mon.start()
            self._started = True
            log.info("MonitorBridge: monitor running")

            # Block this thread until monitor stops
            self._mon.scheduler._t1.join()

        except ImportError as e:
            log.error(
                f"MonitorBridge: could not import monitor.py / event_detection_notifier.py — "
                f"make sure those files are in the project root. Error: {e}"
            )
            # Register a stub store so tools.py doesn't crash
            tools.set_monitor_store(_StubStore())
        except Exception as e:
            log.error(f"MonitorBridge crashed: {e}", exc_info=True)
            tools.set_monitor_store(_StubStore())

    # ── Event callback (called from monitor thread) ────────────────────────────

    def _on_notifier_event(self, event) -> None:
        """
        Runs in the monitor thread. Converts Event → dict and safely
        puts it on the asyncio queue in the main thread.
        """
        payload = {
            "rule_id":   event.rule_id,
            "name":      event.rule_name,
            "type":      event.rule_type,
            "timestamp": event.timestamp,
            "details":   event.details,
            # Mark as critical if it's a threshold breach — agent will auto-respond
            "severity":  "critical" if event.rule_type == "threshold" else "info",
        }
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._event_queue.put_nowait, payload)

    # ── Snapshot accessor ──────────────────────────────────────────────────────

    @property
    def is_ready(self) -> bool:
        return self._started and self._mon is not None


# ── Stub store for when monitor fails to load (dev/Linux) ─────────────────────

class _StubStore:
    """Falls back gracefully if monitor.py can't import (e.g., running on Linux for dev)."""

    def all(self):
        return {
            "live":    {"cpu": {"utilization_percent": 0}, "memory": {"in_use_gb": 0}},
            "medium":  {},
            "static":  {},
            "context": {},
        }

    def get(self, key):
        return self.all().get(key)
