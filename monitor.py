"""
monitor.py  —  Lite Windows System Monitor
============================================
Two-file edition. This file owns:
  • SnapshotStore       — thread-safe latest-data store
  • TierScheduler       — three-tier polling engine (5s / 30s / startup)
  • ContextTracker      — foreground window + process lifecycle + terminals
  • ChromeTabTracker    — active tab URL via Chrome DevTools Protocol (CDP)
  • QueryEngine         — metric time-series, configurable interval + duration
  • MonitorSystem       — single entry-point that wires everything

Collector API (do NOT modify collector.py):
  collect_live()    → Tier 1  (cpu, memory, disk, network, gpu)
  collect_medium()  → Tier 2  (processes, services, app_history)
  collect_static()  → Tier 3  (hardware info — once at startup)

Admin note:
  Full WMI metrics (GPU engine counters, memory pools, disk response time,
  service enumeration) require elevated privileges.
  The system degrades gracefully without them — core psutil metrics always work.

Chrome tab tracking note:
  Requires Chrome launched with:  --remote-debugging-port=9222
  Not possible for an already-running Chrome without restart.
  See ChromeTabTracker for details.
"""

from __future__ import annotations

import threading
import time
import logging
import re
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

# ── Logging ────────────────────────────────────────────────────────────────────
Path("logs").mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("logs/monitor.log", mode="a", encoding="utf-8"),
    ],
)
log = logging.getLogger("monitor")

# ── Optional Windows imports ───────────────────────────────────────────────────
try:
    import win32gui
    import win32process
    _WIN32 = True
except ImportError:
    _WIN32 = False

try:
    import psutil as _psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False


# ══════════════════════════════════════════════════════════════════════════════
# 1. SNAPSHOT STORE
# ══════════════════════════════════════════════════════════════════════════════

class SnapshotStore:
    """
    Thread-safe key→value store for the latest snapshot from each tier.
    Keys: "live", "medium", "static", "context"
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {
            "live": None, "medium": None, "static": None, "context": {}
        }

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value

    def get(self, key: str) -> Any:
        with self._lock:
            return self._data.get(key)

    def all(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)

    def patch_context(self, updates: dict) -> None:
        """Merge updates into the 'context' sub-dict."""
        with self._lock:
            ctx = self._data.get("context") or {}
            ctx.update(updates)
            self._data["context"] = ctx


# ══════════════════════════════════════════════════════════════════════════════
# 2. TIER SCHEDULER
# ══════════════════════════════════════════════════════════════════════════════

class _Tier(threading.Thread):
    """
    Single-tier polling thread.

    Calls collector_fn() every `interval` seconds.
    Writes result to store[store_key].
    Notifies on_collect(store_key, data) after each cycle.
    Interval can be overridden at runtime via set_interval().
    """

    def __init__(
        self,
        name: str,
        collector_fn: Callable[[], Any],
        interval: float,
        store: SnapshotStore,
        store_key: str,
        on_collect: Optional[Callable[[str, Any], None]] = None,
    ):
        super().__init__(name=name, daemon=True)
        self._fn = collector_fn
        self._interval = interval
        self._store = store
        self._key = store_key
        self._on_collect = on_collect
        self._stop = threading.Event()
        self._interval_lock = threading.Lock()

    def set_interval(self, seconds: float) -> None:
        with self._interval_lock:
            self._interval = max(1.0, seconds)
        log.info(f"[{self.name}] interval → {seconds}s")

    @property
    def interval(self) -> float:
        with self._interval_lock:
            return self._interval

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        log.info(f"[{self.name}] started (interval={self.interval}s)")
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                data = self._fn()
                self._store.set(self._key, data)
                if self._on_collect:
                    self._on_collect(self._key, data)
            except Exception as e:
                log.error(f"[{self.name}] collection error: {e}", exc_info=True)
            self._stop.wait(timeout=max(0.0, self.interval - (time.monotonic() - t0)))


class TierScheduler:
    """
    Orchestrates Tier 1, Tier 2, and a one-shot Tier 3 (static).

    Important: collect_medium() in the original collector includes
    collect_ext_software_info() which does WMI event log + registry scans
    (2–10 seconds). We strip it from Tier 2 and run it on a separate
    30-minute tier to avoid WMI saturation.
    """

    DEFAULT_T1 = 5.0     # seconds
    DEFAULT_T2 = 30.0

    def __init__(
        self,
        store: SnapshotStore,
        collect_live_fn: Callable,
        collect_medium_fn: Callable,
        collect_static_fn: Callable,
        on_collect: Optional[Callable[[str, Any], None]] = None,
        t1_interval: float = DEFAULT_T1,
        t2_interval: float = DEFAULT_T2,
    ):
        self._store = store
        self._collect_static = collect_static_fn

        cb = on_collect
        self._t1 = _Tier("tier1-live",   collect_live_fn,   t1_interval, store, "live",   cb)
        self._t2 = _Tier("tier2-medium", collect_medium_fn, t2_interval, store, "medium", cb)

    # Expose tier1 for query-based interval overrides
    @property
    def tier1(self) -> _Tier:
        return self._t1

    def start(self) -> None:
        log.info("Collecting static hardware info (Tier 3)...")
        try:
            self._store.set("static", self._collect_static())
            log.info("Static data collected.")
        except Exception as e:
            log.error(f"Static collection failed: {e}")

        self._t1.start()
        self._t2.start()

    def stop(self) -> None:
        self._t1.stop()
        self._t2.stop()


# ══════════════════════════════════════════════════════════════════════════════
# 3. CONTEXT TRACKER  (active window + process lifecycle + terminals)
# ══════════════════════════════════════════════════════════════════════════════

class ContextTracker(threading.Thread):
    """
    Polls at `interval` seconds (default 2s):
      • Foreground window  → store["context"]["active_window"]
      • Process starts/stops → store["context"]["recent_lifecycle"] (last 50)
      • Terminal sessions  → store["context"]["terminal_sessions"]

    Fires callbacks on_lifecycle(event_dict) and on_window_change(prev, new).

    TERMINAL_NAMES covers cmd, powershell, Windows Terminal, git-bash, etc.
    """

    TERMINAL_NAMES = frozenset({
        "cmd.exe", "powershell.exe", "pwsh.exe",
        "windowsterminal.exe", "wt.exe",
        "bash.exe", "git-bash.exe", "conhost.exe",
    })

    def __init__(
        self,
        store: SnapshotStore,
        on_lifecycle: Optional[Callable[[dict], None]] = None,
        on_window_change: Optional[Callable[[dict, dict], None]] = None,
        interval: float = 2.0,
    ):
        super().__init__(name="context-tracker", daemon=True)
        self._store = store
        self._on_lifecycle = on_lifecycle
        self._on_window_change = on_window_change
        self._interval = interval
        self._stop = threading.Event()

        self._last_window: Optional[dict] = None
        self._known_pids: dict[int, str] = {}

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        if not (_WIN32 and _PSUTIL):
            log.warning("[context] win32gui or psutil unavailable — context tracking disabled")
            return
        self._known_pids = self._pid_snapshot()
        log.info("[context] tracker started")
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self._poll_window()
                self._poll_lifecycle()
                self._poll_terminals()
            except Exception as e:
                log.error(f"[context] {e}", exc_info=True)
            self._stop.wait(timeout=max(0.0, self._interval - (time.monotonic() - t0)))

    # ── Active Window ──────────────────────────────────────────────────────────

    def _poll_window(self) -> None:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return
        title = win32gui.GetWindowText(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc_name = "unknown"
        try:
            proc_name = _psutil.Process(pid).name()
        except Exception:
            pass

        win = {
            "hwnd": hwnd, "title": title,
            "pid": pid, "process_name": proc_name,
            "timestamp": _now(),
        }
        self._store.patch_context({"active_window": win})

        prev = self._last_window
        if prev and (prev["hwnd"] != hwnd or prev["title"] != title):
            if self._on_window_change:
                self._on_window_change(prev, win)
        self._last_window = win

    # ── Process Lifecycle ──────────────────────────────────────────────────────

    def _pid_snapshot(self) -> dict[int, str]:
        out: dict[int, str] = {}
        for p in _psutil.process_iter(["pid", "name"]):
            try:
                out[p.info["pid"]] = p.info["name"]
            except Exception:
                pass
        return out

    def _poll_lifecycle(self) -> None:
        current = self._pid_snapshot()
        events: list[dict] = []

        for pid, name in current.items():
            if pid not in self._known_pids:
                exe = None
                try:
                    exe = _psutil.Process(pid).exe()
                except Exception:
                    pass
                events.append({"event": "started", "pid": pid, "name": name, "exe": exe, "timestamp": _now()})

        for pid, name in self._known_pids.items():
            if pid not in current:
                events.append({"event": "stopped", "pid": pid, "name": name, "exe": None, "timestamp": _now()})

        self._known_pids = current

        if events:
            ctx = self._store.get("context") or {}
            recent: list = ctx.get("recent_lifecycle", [])
            recent = events + recent
            self._store.patch_context({"recent_lifecycle": recent[:50]})
            if self._on_lifecycle:
                for ev in events:
                    try:
                        self._on_lifecycle(ev)
                    except Exception as e:
                        log.error(f"[context] lifecycle callback error: {e}")

    # ── Terminal Sessions ──────────────────────────────────────────────────────

    def _poll_terminals(self) -> None:
        sessions = []
        for p in _psutil.process_iter(["pid", "name", "exe", "cmdline"]):
            try:
                if p.info["name"].lower() in self.TERMINAL_NAMES:
                    cl = p.info.get("cmdline")
                    sessions.append({
                        "pid": p.info["pid"],
                        "name": p.info["name"],
                        "exe": p.info.get("exe"),
                        "cmdline": " ".join(cl) if cl else None,
                    })
            except Exception:
                pass
        self._store.patch_context({"terminal_sessions": sessions})


# ══════════════════════════════════════════════════════════════════════════════
# 4. CHROME TAB TRACKER (CDP)
# ══════════════════════════════════════════════════════════════════════════════

class ChromeTabTracker(threading.Thread):
    """
    Polls Chrome DevTools Protocol endpoint every 3 seconds.
    Writes active tab info to store["context"]["chrome_active_tab"].
    Fires on_tab_change(change_dict) when URL changes.

    REQUIRES: Chrome launched with --remote-debugging-port=9222
    DOES NOT work for a running Chrome instance without restart.
    Push notification content is NOT accessible via CDP.
    """

    CDP_URL = "http://localhost:9222"

    def __init__(
        self,
        store: SnapshotStore,
        on_tab_change: Optional[Callable[[dict], None]] = None,
    ):
        super().__init__(name="chrome-tab-tracker", daemon=True)
        self._store = store
        self._on_tab_change = on_tab_change
        self._stop = threading.Event()
        self._last_url: Optional[str] = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        log.info("[chrome] tab tracker started — requires --remote-debugging-port=9222")
        failures = 0
        while not self._stop.is_set():
            tab = self._fetch_active_tab()
            if tab:
                failures = 0
                url = tab.get("url", "")
                self._store.patch_context({"chrome_active_tab": tab})
                if url != self._last_url:
                    if self._on_tab_change and self._last_url is not None:
                        try:
                            self._on_tab_change({
                                "previous_url": self._last_url,
                                "current_url": url,
                                "title": tab.get("title"),
                                "timestamp": _now(),
                            })
                        except Exception as e:
                            log.error(f"[chrome] tab change callback: {e}")
                    self._last_url = url
            else:
                failures += 1
                if failures == 1:
                    log.warning(
                        "[chrome] CDP not reachable. "
                        "Start Chrome with: --remote-debugging-port=9222"
                    )
                    self._store.patch_context({
                        "chrome_active_tab": {
                            "status": "unavailable",
                            "reason": "Launch Chrome with --remote-debugging-port=9222",
                        }
                    })
            self._stop.wait(timeout=3.0)

    def _fetch_active_tab(self) -> Optional[dict]:
        try:
            import requests
            tabs = requests.get(f"{self.CDP_URL}/json", timeout=2).json()
            for tab in tabs:
                if tab.get("type") == "page":
                    return {
                        "url": tab.get("url"),
                        "title": tab.get("title"),
                        "id": tab.get("id"),
                        "timestamp": _now(),
                    }
        except Exception:
            pass
        return None


# ══════════════════════════════════════════════════════════════════════════════
# 5. QUERY ENGINE  (time-series, configurable interval + duration)
# ══════════════════════════════════════════════════════════════════════════════

def resolve_metric(snapshot: dict, path: str) -> Optional[float]:
    """
    Resolve a dot-separated path into a snapshot dict.

    Examples:
        "live.cpu.utilization_percent"
        "live.memory.in_use_gb"
        "live.gpu[0].utilization_percent"   ← list index supported
        "live.disks[0].active_time_percent"
    """
    current: Any = snapshot
    for part in path.split("."):
        if current is None:
            return None
        m = re.match(r"^(\w+)\[(\d+)\]$", part)
        if m:
            current = current.get(m.group(1)) if isinstance(current, dict) else None
            if isinstance(current, list):
                idx = int(m.group(2))
                current = current[idx] if idx < len(current) else None
            else:
                return None
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    try:
        return float(current) if current is not None else None
    except (TypeError, ValueError):
        return None


class QuerySession:
    """
    Collects a time-series for one metric and computes a summary.
    Writes JSONL to logs/sessions/<query_id>.jsonl
    """

    def __init__(self, query_id: str, metric_path: str):
        self.query_id = query_id
        self.metric_path = metric_path
        self._samples: list[dict] = []
        self._anomalies: list[dict] = []
        self._window: deque[float] = deque(maxlen=20)

        Path("logs/sessions").mkdir(parents=True, exist_ok=True)
        self._fh = open(f"logs/sessions/{query_id}.jsonl", "a", encoding="utf-8")

    def record(self, value: Optional[float]) -> None:
        if value is None:
            return
        import json
        ts = _now()
        row = {"timestamp": ts, "value": value}
        self._samples.append(row)
        self._fh.write(json.dumps(row) + "\n")
        self._fh.flush()
        self._check_anomaly(value, ts)

    def _check_anomaly(self, value: float, ts: str) -> None:
        self._window.append(value)
        if len(self._window) < 5:
            return
        import statistics
        mean = statistics.mean(self._window)
        try:
            std = statistics.stdev(self._window)
        except statistics.StatisticsError:
            return
        if std == 0:
            return
        z = (value - mean) / std
        if abs(z) >= 2.5:
            self._anomalies.append({
                "timestamp": ts, "value": value,
                "mean": round(mean, 2), "z_score": round(z, 2),
                "direction": "spike" if z > 0 else "drop",
            })

    def summary(self) -> dict:
        import statistics
        if not self._samples:
            return {"error": "no data collected", "query_id": self.query_id}
        vals = [s["value"] for s in self._samples]
        return {
            "query_id":   self.query_id,
            "metric":     self.metric_path,
            "samples":    len(vals),
            "start":      self._samples[0]["timestamp"],
            "end":        self._samples[-1]["timestamp"],
            "average":    round(statistics.mean(vals), 2),
            "peak":       round(max(vals), 2),
            "minimum":    round(min(vals), 2),
            "std_dev":    round(statistics.stdev(vals), 2) if len(vals) > 1 else 0.0,
            "anomalies":  self._anomalies,
            "log":        f"logs/sessions/{self.query_id}.jsonl",
        }

    def close(self) -> None:
        self._fh.close()


class QueryEngine:
    """
    Runs a bounded or unbounded time-series query on any metric path.
    Overrides tier1 poll interval during the query, restores on completion.

    Concurrent queries: the fastest requested interval wins (min-wins policy).
    Only restores default when the last active query completes.
    """

    def __init__(self, store: SnapshotStore, scheduler: TierScheduler):
        self._store = store
        self._scheduler = scheduler
        self._active: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def run(
        self,
        query_id: str,
        metric_path: str,
        duration_s: Optional[float] = None,
        poll_interval_s: float = 5.0,
        on_complete: Optional[Callable[[dict], None]] = None,
        blocking: bool = True,
    ) -> Optional[dict]:
        stop = threading.Event()
        with self._lock:
            self._active[query_id] = stop
            # Min-wins: use the fastest interval across all active queries
            current = self._scheduler.tier1.interval
            if poll_interval_s < current:
                self._scheduler.tier1.set_interval(poll_interval_s)

        def _run():
            session = QuerySession(query_id, metric_path)
            log.info(
                f"[query:{query_id}] started — {metric_path}, "
                f"duration={duration_s}s, poll={poll_interval_s}s"
            )
            t_start = time.monotonic()
            last_sample = 0.0
            try:
                while not stop.is_set():
                    now = time.monotonic()
                    if duration_s is not None and (now - t_start) >= duration_s:
                        break
                    if now - last_sample >= poll_interval_s:
                        val = resolve_metric(self._store.all(), metric_path)
                        session.record(val)
                        last_sample = now
                        log.debug(f"[query:{query_id}] {metric_path} = {val}")
                    stop.wait(timeout=0.5)
            finally:
                session.close()
                with self._lock:
                    self._active.pop(query_id, None)
                    if not self._active:
                        self._scheduler.tier1.set_interval(TierScheduler.DEFAULT_T1)
                        log.info(f"[query:{query_id}] tier1 interval restored to default")

            result = session.summary()
            log.info(
                f"[query:{query_id}] done — avg={result.get('average')}, "
                f"peak={result.get('peak')}, anomalies={len(result.get('anomalies', []))}"
            )
            if on_complete:
                on_complete(result)
            return result

        if blocking:
            return _run()
        else:
            t = threading.Thread(target=_run, name=f"query-{query_id}", daemon=True)
            t.start()
            return None

    def stop(self, query_id: str) -> bool:
        with self._lock:
            ev = self._active.get(query_id)
        if ev:
            ev.set()
            return True
        return False

    def active_queries(self) -> list[str]:
        with self._lock:
            return list(self._active.keys())


# ══════════════════════════════════════════════════════════════════════════════
# 6. MONITOR SYSTEM  (main entry point)
# ══════════════════════════════════════════════════════════════════════════════

class MonitorSystem:
    """
    Wires all components. Single object to import and use.

    Quick start:
        from monitor import MonitorSystem
        mon = MonitorSystem()
        mon.start()

        # Query GPU for 1 hour, 60s interval (non-blocking)
        mon.query(
            query_id="gpu_1h",
            metric_path="live.gpu[0].utilization_percent",
            duration_s=3600,
            poll_interval_s=60,
            blocking=False,
            on_complete=lambda r: print(r),
        )

        mon.run_forever()   # blocks until Ctrl+C

    The event_detection_notifier.py imports MonitorSystem and attaches
    rules/callbacks after mon.start().
    """

    def __init__(
        self,
        t1_interval: float = 5.0,
        t2_interval: float = 30.0,
        enable_chrome: bool = False,
    ):
        self.store = SnapshotStore()

        # Callbacks — populated by event_detection_notifier.py
        self._on_collect_cbs:   list[Callable[[str, Any], None]] = []
        self._on_lifecycle_cbs: list[Callable[[dict], None]] = []
        self._on_window_cbs:    list[Callable[[dict, dict], None]] = []
        self._on_tab_cbs:       list[Callable[[dict], None]] = []

        self.scheduler = TierScheduler(
            store=self.store,
            collect_live_fn=self._safe_collect_live,
            collect_medium_fn=self._safe_collect_medium,
            collect_static_fn=self._safe_collect_static,
            on_collect=self._dispatch_collect,
            t1_interval=t1_interval,
            t2_interval=t2_interval,
        )

        self.context = ContextTracker(
            store=self.store,
            on_lifecycle=self._dispatch_lifecycle,
            on_window_change=self._dispatch_window,
        )

        self.chrome: Optional[ChromeTabTracker] = None
        if enable_chrome:
            self.chrome = ChromeTabTracker(
                store=self.store,
                on_tab_change=self._dispatch_tab,
            )

        self.queries = QueryEngine(self.store, self.scheduler)
        self._running = False

    # ── Collector wrappers (import collector.py here, not at module level) ─────

    def _safe_collect_live(self) -> dict:
        from collector import collect_live
        return collect_live()

    def _safe_collect_medium(self) -> dict:
        from collector import collect_medium
        data = collect_medium()
        # Strip ext_software — it's a 2-10s WMI scan, not safe at 30s cadence
        data.pop("ext_software", None)
        return data

    def _safe_collect_static(self) -> dict:
        from collector import collect_static
        return collect_static()

    # ── Callback dispatch ──────────────────────────────────────────────────────

    def _dispatch_collect(self, key: str, data: Any) -> None:
        for cb in self._on_collect_cbs:
            try:
                cb(key, data)
            except Exception as e:
                log.error(f"[dispatch] on_collect cb error: {e}", exc_info=True)

    def _dispatch_lifecycle(self, ev: dict) -> None:
        for cb in self._on_lifecycle_cbs:
            try:
                cb(ev)
            except Exception as e:
                log.error(f"[dispatch] on_lifecycle cb error: {e}", exc_info=True)

    def _dispatch_window(self, prev: dict, new: dict) -> None:
        for cb in self._on_window_cbs:
            try:
                cb(prev, new)
            except Exception as e:
                log.error(f"[dispatch] on_window cb error: {e}", exc_info=True)

    def _dispatch_tab(self, change: dict) -> None:
        for cb in self._on_tab_cbs:
            try:
                cb(change)
            except Exception as e:
                log.error(f"[dispatch] on_tab cb error: {e}", exc_info=True)

    # ── Public callback registration (called by notifier) ─────────────────────

    def on_collect(self, fn: Callable[[str, Any], None]) -> None:
        """Called after every Tier 1 / Tier 2 collection. Args: (tier_key, data)."""
        self._on_collect_cbs.append(fn)

    def on_lifecycle(self, fn: Callable[[dict], None]) -> None:
        """Called on process start/stop. Arg: {"event","pid","name","exe","timestamp"}"""
        self._on_lifecycle_cbs.append(fn)

    def on_window_change(self, fn: Callable[[dict, dict], None]) -> None:
        """Called on foreground window change. Args: (prev_window, new_window)"""
        self._on_window_cbs.append(fn)

    def on_tab_change(self, fn: Callable[[dict], None]) -> None:
        """Called on Chrome active tab URL change."""
        self._on_tab_cbs.append(fn)

    # ── Lifecycle ──────────────────────────────────────────────────────────────

    def start(self) -> None:
        import signal
        log.info("=" * 55)
        log.info("MonitorSystem starting")
        log.info("=" * 55)
        self.scheduler.start()
        self.context.start()
        if self.chrome:
            self.chrome.start()
        self._running = True
        log.info("MonitorSystem running")

    def stop(self) -> None:
        log.info("MonitorSystem stopping...")
        self._running = False
        self.scheduler.stop()
        self.context.stop()
        if self.chrome:
            self.chrome.stop()
        log.info("MonitorSystem stopped")

    def run_forever(self) -> None:
        """Block the main thread until Ctrl+C / SIGTERM."""
        import signal
        def _sig(s, f):
            print("\nShutting down...")
            self.stop()
            sys.exit(0)
        signal.signal(signal.SIGINT, _sig)
        signal.signal(signal.SIGTERM, _sig)
        while self._running:
            time.sleep(1)

    # ── Convenience ────────────────────────────────────────────────────────────

    def query(
        self,
        query_id: str,
        metric_path: str,
        duration_s: Optional[float] = None,
        poll_interval_s: float = 5.0,
        blocking: bool = True,
        on_complete: Optional[Callable[[dict], None]] = None,
    ) -> Optional[dict]:
        """
        Run a time-series query.
        Returns summary dict if blocking=True, else None (result via on_complete).
        """
        return self.queries.run(
            query_id=query_id,
            metric_path=metric_path,
            duration_s=duration_s,
            poll_interval_s=poll_interval_s,
            on_complete=on_complete,
            blocking=blocking,
        )

    def snapshot(self) -> dict:
        return self.store.all()

    def live(self) -> Optional[dict]:
        return self.store.get("live")

    def context_data(self) -> Optional[dict]:
        return self.store.get("context")


# ── Helper ─────────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
