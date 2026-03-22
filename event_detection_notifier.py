"""
event_detection_notifier.py  —  Rule Engine + Notification System
===================================================================
Attaches to MonitorSystem and fires desktop (or console) notifications
when rules trigger.

RULE TYPES
  threshold  — numeric metric crosses a value  (cpu %, memory GB, etc.)
  lifecycle  — process starts or stops
  service    — Windows service changes state
  window     — specific app gains foreground focus
  url        — Chrome active tab URL matches a pattern

DEBOUNCING
  Every rule has cooldown_s (default 60 s).
  Threshold rules also use hysteresis — the metric must drop BACK BELOW
  the threshold before the rule can re-fire. This prevents notification
  storms when a metric hovers at the boundary.

NOTIFICATION BACKENDS
  Primary  : win10toast  (pip install win10toast)
  Fallback : console print  (always works)

USAGE
  # As a library — import and call setup():
      from event_detection_notifier import EventNotifier
      from monitor import MonitorSystem

      mon = MonitorSystem()
      notifier = EventNotifier(mon)
      notifier.add_cpu_alert(threshold=90)
      notifier.add_process_alert("notepad.exe", event="stopped")
      mon.start()
      mon.run_forever()

  # As a standalone script — runs a demo:
      python event_detection_notifier.py
"""

from __future__ import annotations

import re
import time
import queue
import threading
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

log = logging.getLogger("notifier")

# ── Optional: Windows toast notifications ──────────────────────────────────────
try:
    from win10toast import ToastNotifier as _Toaster
    _TOAST = True
except ImportError:
    _TOAST = False


# ══════════════════════════════════════════════════════════════════════════════
# 1. RULE DEFINITIONS
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class Rule:
    """
    Describes one detection rule.

    Fields used per rule_type:
      threshold  → metric_path, operator, threshold, hysteresis
      lifecycle  → process_name, lifecycle_event ("started"|"stopped"|"both")
      service    → service_name, target_state (optional, e.g. "Stopped")
      window     → window_app  (partial match on process name or window title)
      url        → url_pattern (regex applied to Chrome active tab URL)
    """
    id:             str
    name:           str
    rule_type:      str          # threshold | lifecycle | service | window | url
    cooldown_s:     float = 60.0
    enabled:        bool  = True

    # threshold
    metric_path:    Optional[str]   = None  # e.g. "live.cpu.utilization_percent"
    operator:       Optional[str]   = None  # > | < | >= | <= | ==
    threshold:      Optional[float] = None
    hysteresis:     bool            = True  # must recover before re-firing

    # lifecycle
    process_name:    Optional[str] = None   # exact or glob (* ? supported)
    lifecycle_event: Optional[str] = None  # started | stopped | both

    # service
    service_name:   Optional[str] = None
    target_state:   Optional[str] = None   # Stopped | Running | ...

    # window
    window_app:     Optional[str] = None   # partial match (regex ok)

    # url
    url_pattern:    Optional[str] = None   # regex

    # ── internal state (not part of the public interface) ─────────────────────
    _last_fired:      float = field(default=0.0,   repr=False)
    _below_threshold: bool  = field(default=True,  repr=False)  # hysteresis gate
    _last_svc_state:  Optional[str] = field(default=None, repr=False)

    def can_fire(self) -> bool:
        return self.enabled and (time.monotonic() - self._last_fired) >= self.cooldown_s

    def mark_fired(self) -> None:
        self._last_fired = time.monotonic()


@dataclass
class Event:
    rule_id:    str
    rule_name:  str
    rule_type:  str
    timestamp:  str
    details:    dict


# ══════════════════════════════════════════════════════════════════════════════
# 2. METRIC PATH RESOLVER
# ══════════════════════════════════════════════════════════════════════════════

_OPERATORS: dict[str, Callable] = {
    ">":  lambda v, t: v > t,
    "<":  lambda v, t: v < t,
    ">=": lambda v, t: v >= t,
    "<=": lambda v, t: v <= t,
    "==": lambda v, t: v == t,
}


def _resolve(snapshot: dict, path: str) -> Optional[float]:
    """
    Resolve dot-separated path into snapshot data. Supports list index [N].

    "live.cpu.utilization_percent"          → float
    "live.gpu[0].utilization_percent"       → float (first GPU)
    "live.disks[1].active_time_percent"     → float (second disk)
    Returns None if the path doesn't exist or the value isn't numeric.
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


# ══════════════════════════════════════════════════════════════════════════════
# 3. RULE ENGINE
# ══════════════════════════════════════════════════════════════════════════════

class RuleEngine:
    """
    Evaluates rules against snapshots and event callbacks.
    Must be fast — called from collection threads (no I/O here).

    evaluate()           ← called after every tier1/tier2 collection
    on_lifecycle()       ← called by ContextTracker on process start/stop
    on_window_change()   ← called by ContextTracker on window switch
    on_tab_change()      ← called by ChromeTabTracker on URL change
    """

    def __init__(self, emit: Callable[[Event], None]):
        self._emit = emit
        self._rules: dict[str, Rule] = {}
        self._lock = threading.Lock()

    # ── Rule management ────────────────────────────────────────────────────────

    def add(self, rule: Rule) -> None:
        with self._lock:
            self._rules[rule.id] = rule
        log.info(f"[rules] ✚ '{rule.id}' — {rule.name}")

    def remove(self, rule_id: str) -> bool:
        with self._lock:
            if rule_id in self._rules:
                del self._rules[rule_id]
                log.info(f"[rules] ✖ removed '{rule_id}'")
                return True
        return False

    def all_rules(self) -> list[Rule]:
        with self._lock:
            return list(self._rules.values())

    # ── Evaluators (called from tier threads — keep them cheap) ───────────────

    def evaluate(self, tier_key: str, data: Any) -> None:
        """Called after each Tier 1 / Tier 2 collection."""
        snapshot = {tier_key: data}
        with self._lock:
            rules = list(self._rules.values())

        for rule in rules:
            if not rule.can_fire():
                continue
            if rule.rule_type == "threshold":
                self._eval_threshold(rule, snapshot)
            elif rule.rule_type == "service" and tier_key == "medium":
                self._eval_service(rule, data)

    def on_lifecycle(self, ev: dict) -> None:
        with self._lock:
            rules = [r for r in self._rules.values()
                     if r.rule_type == "lifecycle" and r.can_fire()]
        for rule in rules:
            if not rule.process_name:
                continue
            pattern = rule.process_name.replace("*", ".*").replace("?", ".")
            if not re.search(pattern, ev.get("name", ""), re.IGNORECASE):
                continue
            want = rule.lifecycle_event or "both"
            if want != "both" and want != ev.get("event"):
                continue
            rule.mark_fired()
            self._emit(Event(
                rule_id=rule.id, rule_name=rule.name, rule_type="lifecycle",
                timestamp=ev.get("timestamp", _now()),
                details={
                    "event": ev.get("event"),
                    "process": ev.get("name"),
                    "pid": ev.get("pid"),
                    "exe": ev.get("exe"),
                },
            ))

    def on_window_change(self, prev: dict, new: dict) -> None:
        with self._lock:
            rules = [r for r in self._rules.values()
                     if r.rule_type == "window" and r.can_fire()]
        for rule in rules:
            if not rule.window_app:
                continue
            pattern = rule.window_app.replace("*", ".*")
            if not (
                re.search(pattern, new.get("process_name", ""), re.IGNORECASE) or
                re.search(pattern, new.get("title", ""), re.IGNORECASE)
            ):
                continue
            rule.mark_fired()
            self._emit(Event(
                rule_id=rule.id, rule_name=rule.name, rule_type="window",
                timestamp=new.get("timestamp", _now()),
                details={
                    "process": new.get("process_name"),
                    "title": new.get("title"),
                    "pid": new.get("pid"),
                    "previous": prev.get("process_name") if prev else None,
                },
            ))

    def on_tab_change(self, change: dict) -> None:
        with self._lock:
            rules = [r for r in self._rules.values()
                     if r.rule_type == "url" and r.can_fire()]
        url = change.get("current_url", "")
        for rule in rules:
            if not rule.url_pattern:
                continue
            if not re.search(rule.url_pattern, url, re.IGNORECASE):
                continue
            rule.mark_fired()
            self._emit(Event(
                rule_id=rule.id, rule_name=rule.name, rule_type="url",
                timestamp=change.get("timestamp", _now()),
                details={
                    "url": url,
                    "title": change.get("title"),
                    "previous_url": change.get("previous_url"),
                },
            ))

    # ── Internal evaluators ────────────────────────────────────────────────────

    def _eval_threshold(self, rule: Rule, snapshot: dict) -> None:
        val = _resolve(snapshot, rule.metric_path)
        if val is None:
            return
        op = _OPERATORS.get(rule.operator)
        if not op:
            return
        triggered = op(val, rule.threshold)

        if rule.hysteresis:
            # Only fire on the rising edge (below→above); reset when metric recovers
            if triggered and rule._below_threshold:
                rule._below_threshold = False
                rule.mark_fired()
                self._fire_threshold(rule, val)
            elif not triggered:
                rule._below_threshold = True
        else:
            if triggered:
                rule.mark_fired()
                self._fire_threshold(rule, val)

    def _fire_threshold(self, rule: Rule, val: float) -> None:
        self._emit(Event(
            rule_id=rule.id, rule_name=rule.name, rule_type="threshold",
            timestamp=_now(),
            details={
                "metric": rule.metric_path,
                "value": val,
                "threshold": rule.threshold,
                "operator": rule.operator,
            },
        ))

    def _eval_service(self, rule: Rule, medium_data: Any) -> None:
        if not isinstance(medium_data, dict):
            return
        for svc in medium_data.get("services", []):
            if not isinstance(svc, dict):
                continue
            name = svc.get("name", "")
            if not rule.service_name:
                continue
            pattern = rule.service_name.replace("*", ".*")
            if not re.search(pattern, name, re.IGNORECASE):
                continue
            state = svc.get("status")
            # Only fire on a state change
            if state == rule._last_svc_state:
                continue
            prev = rule._last_svc_state
            rule._last_svc_state = state
            if rule.target_state and state != rule.target_state:
                continue
            if not rule.can_fire():
                continue
            rule.mark_fired()
            self._emit(Event(
                rule_id=rule.id, rule_name=rule.name, rule_type="service",
                timestamp=_now(),
                details={
                    "service": name,
                    "display_name": svc.get("display_name"),
                    "previous_state": prev,
                    "current_state": state,
                },
            ))


# ══════════════════════════════════════════════════════════════════════════════
# 4. NOTIFICATION DISPATCHER
# ══════════════════════════════════════════════════════════════════════════════

class NotificationDispatcher(threading.Thread):
    """
    Receives Event objects on a bounded queue (maxsize=200).
    Dispatches to Windows toast or console on a dedicated daemon thread.

    Queue is bounded to protect against runaway rule firing.
    Properly debounced rules should never fill it — this is a safety net.
    """

    def __init__(self):
        super().__init__(name="notifier", daemon=True)
        self._q: queue.Queue[Optional[Event]] = queue.Queue(maxsize=200)
        self._stop = threading.Event()
        self._toaster = _Toaster() if _TOAST else None
        self._dropped = 0

    def submit(self, event: Event) -> None:
        try:
            self._q.put_nowait(event)
        except queue.Full:
            self._dropped += 1
            # Log every 10 drops to avoid log spam
            if self._dropped % 10 == 1:
                log.warning(
                    f"[notify] notification queue full — {self._dropped} dropped. "
                    "Check rule cooldown_s settings."
                )

    def stop(self) -> None:
        self._stop.set()
        try:
            self._q.put_nowait(None)   # unblock get()
        except queue.Full:
            pass

    def run(self) -> None:
        log.info(f"[notify] dispatcher started ({'toast' if _TOAST else 'console'})")
        while not self._stop.is_set():
            try:
                ev = self._q.get(timeout=1.0)
                if ev is None:
                    break
                self._send(ev)
                self._q.task_done()
            except queue.Empty:
                continue
            except Exception as e:
                log.error(f"[notify] dispatch error: {e}", exc_info=True)

    def _send(self, ev: Event) -> None:
        title, body = self._format(ev)
        if self._toaster:
            try:
                self._toaster.show_toast(title, body, duration=6, threaded=True)
                return
            except Exception as e:
                log.debug(f"[notify] toast failed: {e}")
        # Console fallback
        sep = "─" * 52
        print(f"\n{sep}")
        print(f"  {title}")
        print(f"  {body.replace(chr(10), chr(10) + '  ')}")
        print(sep)

    @staticmethod
    def _format(ev: Event) -> tuple[str, str]:
        d = ev.details
        ts = ev.timestamp

        if ev.rule_type == "threshold":
            metric = (d.get("metric") or "").split(".")[-1]
            title = f"⚠️  {ev.rule_name}"
            body  = (
                f"{metric}: {d.get('value', '?'):.1f}  "
                f"(threshold {d.get('operator')} {d.get('threshold')})\n"
                f"Time: {ts}"
            )
        elif ev.rule_type == "lifecycle":
            icon  = "🟢" if d.get("event") == "started" else "🔴"
            title = f"{icon}  Process {d.get('event', '').title()}"
            body  = f"{d.get('process')}  (PID {d.get('pid')})\nTime: {ts}"
        elif ev.rule_type == "service":
            title = "🔧  Service State Change"
            body  = (
                f"{d.get('display_name') or d.get('service')}\n"
                f"{d.get('previous_state')} → {d.get('current_state')}\n"
                f"Time: {ts}"
            )
        elif ev.rule_type == "window":
            title = f"🪟  Focus: {d.get('process')}"
            body  = f"{(d.get('title') or '')[:80]}\nTime: {ts}"
        elif ev.rule_type == "url":
            title = f"🌐  URL Match: {ev.rule_name}"
            body  = f"{(d.get('url') or '')[:100]}\nTime: {ts}"
        else:
            title = ev.rule_name
            body  = str(d)

        return title, body


# ══════════════════════════════════════════════════════════════════════════════
# 5. EVENT NOTIFIER  (façade — the one thing callers import)
# ══════════════════════════════════════════════════════════════════════════════

class EventNotifier:
    """
    Glues RuleEngine + NotificationDispatcher to a MonitorSystem instance.

    Usage:
        mon = MonitorSystem()
        notifier = EventNotifier(mon)

        notifier.add_cpu_alert(threshold=90)
        notifier.add_gpu_alert(threshold=85)
        notifier.add_process_alert("notepad.exe", event="stopped")
        notifier.add_service_alert("wuauserv", target_state="Stopped")
        notifier.add_window_alert("chrome")
        notifier.add_url_alert(r"youtube\\.com")

        mon.start()
        mon.run_forever()
    """

    def __init__(self, mon):
        self._mon = mon
        self._dispatcher = NotificationDispatcher()
        self._engine = RuleEngine(emit=self._on_event)
        self._callbacks = []

        # Wire callbacks into MonitorSystem
        mon.on_collect(self._engine.evaluate)
        mon.on_lifecycle(self._engine.on_lifecycle)
        mon.on_window_change(self._engine.on_window_change)
        mon.on_tab_change(self._engine.on_tab_change)

    def on_event(self, callback: Callable[[Event], None]) -> None:
        """Register an external callback for when an event fires."""
        self._callbacks.append(callback)

    def start(self) -> None:
        """Start the notification dispatcher thread."""
        self._dispatcher.start()

    def stop(self) -> None:
        self._dispatcher.stop()

    def _on_event(self, event: Event) -> None:
        log.info(
            f"[EVENT] {event.rule_type.upper()} — {event.rule_name} — {event.details}"
        )
        # Notify the internal dispatcher (for console/toast)
        self._dispatcher.submit(event)
        
        # Notify all external listeners (like MonitorBridge)
        for cb in self._callbacks:
            try:
                cb(event)
            except Exception as e:
                log.error(f"EventNotifier callback error: {e}")

    # ── Rule helpers ───────────────────────────────────────────────────────────

    def add_rule(self, rule: Rule) -> Rule:
        self._engine.add(rule)
        return rule

    def remove_rule(self, rule_id: str) -> bool:
        return self._engine.remove(rule_id)

    def list_rules(self) -> list[Rule]:
        return self._engine.all_rules()

    # ── Convenience builders ───────────────────────────────────────────────────

    def add_cpu_alert(
        self, threshold: float = 90.0, cooldown_s: float = 120.0
    ) -> Rule:
        """Fire when CPU utilization exceeds `threshold` %."""
        return self.add_rule(Rule(
            id=f"cpu_gt_{int(threshold)}",
            name=f"CPU > {threshold}%",
            rule_type="threshold",
            metric_path="live.cpu.utilization_percent",
            operator=">", threshold=threshold,
            cooldown_s=cooldown_s, hysteresis=True,
        ))

    def add_gpu_alert(
        self, threshold: float = 85.0, gpu_index: int = 0, cooldown_s: float = 120.0
    ) -> Rule:
        """Fire when GPU utilization exceeds `threshold` %."""
        return self.add_rule(Rule(
            id=f"gpu{gpu_index}_gt_{int(threshold)}",
            name=f"GPU{gpu_index} > {threshold}%",
            rule_type="threshold",
            metric_path=f"live.gpu[{gpu_index}].utilization_percent",
            operator=">", threshold=threshold,
            cooldown_s=cooldown_s, hysteresis=True,
        ))

    def add_memory_alert(
        self, threshold_gb: float = 14.0, cooldown_s: float = 120.0
    ) -> Rule:
        """Fire when RAM in-use exceeds `threshold_gb` GB."""
        return self.add_rule(Rule(
            id=f"mem_gt_{threshold_gb}gb",
            name=f"Memory > {threshold_gb} GB",
            rule_type="threshold",
            metric_path="live.memory.in_use_gb",
            operator=">", threshold=threshold_gb,
            cooldown_s=cooldown_s, hysteresis=True,
        ))

    def add_process_alert(
        self,
        process_name: str,
        event: str = "stopped",      # "started" | "stopped" | "both"
        cooldown_s: float = 30.0,
    ) -> Rule:
        """
        Fire when a process starts, stops, or both.
        `process_name` supports glob wildcards (* and ?).
        Example: add_process_alert("chrome*", event="started")
        """
        safe_id = re.sub(r"[^a-z0-9_]", "_", process_name.lower())
        return self.add_rule(Rule(
            id=f"proc_{safe_id}_{event}",
            name=f"Process '{process_name}' {event}",
            rule_type="lifecycle",
            process_name=process_name,
            lifecycle_event=event,
            cooldown_s=cooldown_s,
        ))

    def add_service_alert(
        self,
        service_name: str,
        target_state: Optional[str] = None,  # None = any state change
        cooldown_s: float = 30.0,
    ) -> Rule:
        """
        Fire when a Windows service changes state.
        target_state=None fires on ANY change.
        target_state="Stopped" fires only when the service stops.
        """
        safe_id = re.sub(r"[^a-z0-9_]", "_", service_name.lower())
        label = f" → {target_state}" if target_state else ""
        return self.add_rule(Rule(
            id=f"svc_{safe_id}",
            name=f"Service '{service_name}'{label}",
            rule_type="service",
            service_name=service_name,
            target_state=target_state,
            cooldown_s=cooldown_s,
        ))

    def add_window_alert(
        self,
        app_name: str,
        cooldown_s: float = 30.0,
    ) -> Rule:
        """
        Fire when a window matching `app_name` gains focus.
        Matched against both process_name and window title (case-insensitive).
        """
        safe_id = re.sub(r"[^a-z0-9_]", "_", app_name.lower())
        return self.add_rule(Rule(
            id=f"win_{safe_id}",
            name=f"Focus: {app_name}",
            rule_type="window",
            window_app=app_name,
            cooldown_s=cooldown_s,
        ))

    def add_url_alert(
        self,
        url_pattern: str,
        cooldown_s: float = 30.0,
    ) -> Rule:
        """
        Fire when Chrome's active tab URL matches `url_pattern` (regex).
        Requires Chrome launched with --remote-debugging-port=9222.
        Example: add_url_alert(r"youtube\\.com/watch")
        """
        safe_id = re.sub(r"[^a-z0-9_]", "_", url_pattern[:20].lower())
        return self.add_rule(Rule(
            id=f"url_{safe_id}",
            name=f"URL matches: {url_pattern}",
            rule_type="url",
            url_pattern=url_pattern,
            cooldown_s=cooldown_s,
        ))

    def add_custom_threshold(
        self,
        rule_id: str,
        name: str,
        metric_path: str,
        operator: str,
        threshold: float,
        cooldown_s: float = 60.0,
        hysteresis: bool = True,
    ) -> Rule:
        """
        Full-control threshold rule for any metric path.

        metric_path examples:
          "live.cpu.utilization_percent"
          "live.memory.in_use_gb"
          "live.gpu[0].dedicated_vram_used_mb"
          "live.disks[0].active_time_percent"
          "live.network[0].send_kb_s"   ← note: network is a list
        """
        return self.add_rule(Rule(
            id=rule_id, name=name, rule_type="threshold",
            metric_path=metric_path, operator=operator, threshold=threshold,
            cooldown_s=cooldown_s, hysteresis=hysteresis,
        ))


# ══════════════════════════════════════════════════════════════════════════════
# 6. STANDALONE DEMO  (python event_detection_notifier.py)
# ══════════════════════════════════════════════════════════════════════════════

def _demo_basic_alerts(mon, notifier):
    """Example 1 — Resource + process alerts running forever."""
    print("\n[DEMO] Basic Alerts — Ctrl+C to stop\n")

    notifier.add_cpu_alert(threshold=80, cooldown_s=60)
    notifier.add_gpu_alert(threshold=70, cooldown_s=60)
    notifier.add_memory_alert(threshold_gb=12, cooldown_s=60)
    notifier.add_process_alert("notepad.exe", event="started", cooldown_s=10)
    notifier.add_process_alert("notepad.exe", event="stopped", cooldown_s=10)
    notifier.add_service_alert("wuauserv", target_state="Stopped", cooldown_s=30)

    print("Rules registered:")
    for r in notifier.list_rules():
        print(f"  [{r.rule_type:10s}] {r.name}")

    mon.start()
    mon.run_forever()


def _demo_gpu_query(mon, notifier):
    """Example 2 — GPU query for 2 minutes at 10s intervals."""
    print("\n[DEMO] GPU Query — 2 minutes @ 10s intervals\n")
    notifier.add_gpu_alert(threshold=60, cooldown_s=30)

    mon.start()
    time.sleep(6)   # wait for first live snapshot

    def on_done(summary):
        import json
        print("\n" + "="*52)
        print("GPU Query Complete")
        print("="*52)
        print(json.dumps(summary, indent=2, default=str))

    mon.query(
        query_id="gpu_demo",
        metric_path="live.gpu[0].utilization_percent",
        duration_s=120,
        poll_interval_s=10,
        blocking=False,
        on_complete=on_done,
    )

    mon.run_forever()


def _demo_process_stop(mon, notifier):
    """Example 3 — Alert when a specific process stops."""
    print("\n[DEMO] Process Stop Alert\n")
    print("Open Notepad now, then close it — you'll get an alert.\n")

    notifier.add_process_alert("notepad.exe", event="stopped", cooldown_s=5)
    notifier.add_process_alert("notepad.exe", event="started", cooldown_s=5)

    mon.start()
    mon.run_forever()


def _demo_chrome_url(mon, notifier):
    """
    Example 4 — Chrome URL detection.

    Requires Chrome launched with:
        chrome.exe --remote-debugging-port=9222
    """
    print("\n[DEMO] Chrome URL Detection\n")
    print("Requires: chrome.exe --remote-debugging-port=9222\n")

    notifier.add_url_alert(r"youtube\.com/watch", cooldown_s=15)
    notifier.add_url_alert(r"github\.com",         cooldown_s=15)

    mon_chrome = MonitorSystem(enable_chrome=True)
    notifier_chrome = EventNotifier(mon_chrome)
    notifier_chrome.add_url_alert(r"youtube\.com/watch", cooldown_s=15)
    notifier_chrome.add_url_alert(r"github\.com",         cooldown_s=15)
    notifier_chrome.start()
    mon_chrome.start()
    mon_chrome.run_forever()


if __name__ == "__main__":
    import sys
    from monitor import MonitorSystem

    demos = {
        "alerts":  _demo_basic_alerts,
        "gpu":     _demo_gpu_query,
        "process": _demo_process_stop,
        "chrome":  _demo_chrome_url,
    }

    mode = sys.argv[1] if len(sys.argv) > 1 else "alerts"

    if mode not in demos:
        print(f"Usage: python event_detection_notifier.py [{' | '.join(demos)}]")
        sys.exit(1)

    print("=" * 52)
    print(f"  System Monitor — {mode.upper()} demo")
    print("=" * 52)

    mon = MonitorSystem()
    notifier = EventNotifier(mon)
    notifier.start()

    if mode == "chrome":
        _demo_chrome_url(mon, notifier)
    else:
        demos[mode](mon, notifier)


# ── Helper ─────────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
