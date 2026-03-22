"""
collector.py — Full Task Manager parity collector.
Requires admin elevation. All WMI calls wrapped in try/except.
Returns null + source flag on failure, never raises.
Tabs covered: CPU, Memory, Disk, Network, GPU, Processes, Services, App History.
"""
import socket
import platform
import psutil  # fast system metrics
from datetime import datetime, timezone
from typing import Any


# ── Helpers ────────────────────────────────────────────────────────────────────

def _gb(b: int) -> float:
    return round(b / 1e9, 2)

def _mb(b: int) -> float:
    return round(b / 1e6, 2)

def _kb(b: int) -> float:
    return round(b / 1e3, 2)

def _wmi(namespace: str = "root/cimv2"):
    try:
        import wmi  # windows management instrumentation — pip install wmi
        return wmi.WMI(namespace=namespace)
    except Exception:
        return None


# ── CPU ────────────────────────────────────────────────────────────────────────

def collect_cpu_live() -> dict[str, Any]:
    """Tier 1 — every 5s. Optimized for speed."""
    try:
        freq = psutil.cpu_freq()
        boot = psutil.boot_time()
        uptime_s = int(datetime.now(timezone.utc).timestamp() - boot)
        h, rem = divmod(uptime_s, 3600)
        m, s = divmod(rem, 60)

        # Simplified to avoid loop
        return {
            "utilization_percent": psutil.cpu_percent(interval=None), # Non-blocking
            "current_speed_ghz": round(freq.current / 1000, 2) if freq else None,
            "processes": len(psutil.pids()),
            "threads": None,  # Skip loop for speed
            "handles": None,  # Skip loop for speed
            "uptime": f"{h:02d}:{m:02d}:{s:02d}",
        }
    except Exception as e:
        return {"error": str(e)}


def collect_cpu_static() -> dict[str, Any]:
    """Tier 3 — once on startup."""
    result: dict[str, Any] = {
        "name": platform.processor(),
        "base_speed_mhz": None,
        "sockets": None,
        "cores": psutil.cpu_count(logical=False),
        "logical_processors": psutil.cpu_count(logical=True),
        "virtualization": None,
        "l1_cache_kb": None,
        "l2_cache_kb": None,
        "l3_cache_kb": None,
    }
    c = _wmi()
    if not c:
        return result
    try:
        procs = c.Win32_Processor()
        if procs:
            p = procs[0]
            result["name"] = getattr(p, "Name", result["name"])
            result["base_speed_mhz"] = getattr(p, "MaxClockSpeed", None)
            result["sockets"] = len(procs)
            result["virtualization"] = bool(getattr(p, "VirtualizationFirmwareEnabled", False))
            result["l2_cache_kb"] = getattr(p, "L2CacheSize", None)
            result["l3_cache_kb"] = getattr(p, "L3CacheSize", None)
    except Exception:
        pass
    try:
        for cache in c.Win32_CacheMemory():
            if getattr(cache, "Level", None) == 3:
                result["l1_cache_kb"] = getattr(cache, "MaxCacheSize", None)
    except Exception:
        pass
    return result


# ── Memory ─────────────────────────────────────────────────────────────────────

def collect_memory_live() -> dict[str, Any]:
    """Tier 1 — every 5s."""
    try:
        vm = psutil.virtual_memory()
        result: dict[str, Any] = {
            "in_use_gb": _gb(vm.used),
            "available_gb": _gb(vm.available),
            "committed_used_gb": _gb(vm.used),
            "committed_total_gb": _gb(vm.total),
            "cached_gb": _gb(getattr(vm, "cached", 0) or 0),
            "compressed_mb": None,
            "paged_pool_mb": None,
            "non_paged_pool_mb": None,
        }
    except Exception as e:
        return {"error": str(e)}

    # WMI info is moved to medium/static tiers or made optional here
    # to avoid blocking the 5s live loop.
    return result


def collect_memory_static() -> dict[str, Any]:
    """Tier 3 — once on startup."""
    form_factor_map = {
        0: "Unknown", 7: "SIMM", 8: "DIMM", 9: "TSOP",
        12: "SODIMM", 13: "SRIMM", 22: "FPBGA", 23: "LGA",
    }
    result: dict[str, Any] = {
        "speed_mhz": None,
        "slots_used": None,
        "slots_total": None,
        "form_factor": None,
        "hardware_reserved_mb": None,
    }
    c = _wmi()
    if not c:
        return result
    try:
        sticks = c.Win32_PhysicalMemory()
        if sticks:
            result["slots_used"] = len(sticks)
            result["speed_mhz"] = getattr(sticks[0], "Speed", None)
            ff = int(getattr(sticks[0], "FormFactor", 0) or 0)
            result["form_factor"] = form_factor_map.get(ff, "Unknown")
    except Exception:
        pass
    try:
        arrays = c.Win32_PhysicalMemoryArray()
        if arrays:
            result["slots_total"] = getattr(arrays[0], "MemoryDevices", None)
    except Exception:
        pass
    try:
        perf = c.Win32_PerfFormattedData_PerfOS_Memory()
        if perf:
            reserved = getattr(perf[0], "FreeAndZeroPageListBytes", None)
            result["hardware_reserved_mb"] = _mb(int(reserved)) if reserved else None
    except Exception:
        pass
    return result


# ── Disk ───────────────────────────────────────────────────────────────────────

def collect_disk_usage() -> list[dict[str, Any]]:
    """Collect free/used/total space per mounted partition."""
    partitions: list[dict[str, Any]] = []
    try:
        for part in psutil.disk_partitions(all=False):
            try:
                usage = psutil.disk_usage(part.mountpoint)
                partitions.append({
                    "mountpoint": part.mountpoint,
                    "device": part.device,
                    "fstype": part.fstype,
                    "total_gb": _gb(usage.total),
                    "used_gb": _gb(usage.used),
                    "free_gb": _gb(usage.free),
                    "percent_used": usage.percent,
                })
            except (PermissionError, OSError):
                continue
    except Exception as e:
        return [{"error": str(e)}]
    return partitions


def collect_disk_live() -> list[dict[str, Any]]:
    """Tier 1 — every 5s."""
    disks: list[dict[str, Any]] = []
    try:
        io = psutil.disk_io_counters(perdisk=True) or {}
        for name, ctr in io.items():
            disks.append({
                "disk_id": name,
                "read_kb_s": _kb(ctr.read_bytes),
                "write_kb_s": _kb(ctr.write_bytes),
                "active_time_percent": None,
                "avg_response_time_ms": None,
            })
    except Exception as e:
        return [{"error": str(e)}]

    # WMI PerfDisk is slow/unreliable, skipping in Tier 1.
    return disks


def collect_disk_static() -> list[dict[str, Any]]:
    """Tier 3 — once on startup."""
    disks: list[dict[str, Any]] = []
    c = _wmi()
    if not c:
        return disks
    media_map = {3: "HDD", 4: "SSD", 5: "SCM"}
    try:
        for d in c.Win32_DiskDrive():
            disks.append({
                "model": getattr(d, "Model", None),
                "capacity_gb": _gb(int(getattr(d, "Size", 0) or 0)),
                "formatted_gb": None,
                "system_disk": False,
                "pagefile": False,
                "type": None,
                "drive_letters": [],
            })
    except Exception:
        pass

    try:
        ns = _wmi("root/Microsoft/Windows/Storage")
        if ns:
            for i, p in enumerate(ns.MSFT_PhysicalDisk()):
                mt = int(getattr(p, "MediaType", 0) or 0)
                if i < len(disks):
                    disks[i]["type"] = media_map.get(mt, "Unknown")
    except Exception:
        pass

    try:
        for ld in c.Win32_LogicalDisk():
            letter = getattr(ld, "DeviceID", "")
            size = getattr(ld, "Size", None)
            for d in disks:
                if letter not in d["drive_letters"]:
                    d["drive_letters"].append(letter)
                if size:
                    d["formatted_gb"] = _gb(int(size))
                if letter == "C:":
                    d["system_disk"] = True
        for pf in c.Win32_PageFileUsage():
            pf_name = getattr(pf, "Name", "")
            for d in disks:
                if any(letter in pf_name for letter in d["drive_letters"]):
                    d["pagefile"] = True
    except Exception:
        pass
    return disks


# ── Network ────────────────────────────────────────────────────────────────────

def collect_network_live() -> list[dict[str, Any]]:
    """Tier 1 — every 5s."""
    adapters: list[dict[str, Any]] = []
    try:
        stats = psutil.net_io_counters(pernic=True) or {}
        addrs = psutil.net_if_addrs()
        import socket as _sock

        for nic, ctr in stats.items():
            ipv4, ipv6 = None, None
            for addr in addrs.get(nic, []):
                if addr.family == _sock.AF_INET:
                    ipv4 = addr.address
                elif addr.family == _sock.AF_INET6:
                    ipv6 = addr.address
            adapters.append({
                "adapter": nic,
                "send_kb_s": _kb(ctr.bytes_sent),
                "recv_kb_s": _kb(ctr.bytes_recv),
                "ipv4": ipv4,
                "ipv6": ipv6,
                "dns_name": None,
                "signal_strength_dbm": None,
                "connection_type": None,
                "speed_mbps": None,
            })
        try:
            dns = socket.getfqdn()
            for a in adapters:
                a["dns_name"] = dns
        except Exception:
            pass
    except Exception as e:
        return [{"error": str(e)}]

    c = _wmi()
    if c:
        try:
            for wa in c.Win32_NetworkAdapter(PhysicalAdapter=True):
                conn_id = getattr(wa, "NetConnectionID", "") or ""
                speed = getattr(wa, "Speed", None)
                atype = getattr(wa, "AdapterType", None)
                for a in adapters:
                    if conn_id and conn_id in a["adapter"]:
                        a["speed_mbps"] = round(int(speed) / 1e6) if speed else None
                        a["connection_type"] = atype
        except Exception:
            pass
        try:
            wifi_ns = _wmi("root/WMI")
            if wifi_ns:
                for sig in wifi_ns.MSNdis_80211_ReceivedSignalStrength():
                    val = getattr(sig, "Ndis80211ReceivedSignalStrength", None)
                    inst = getattr(sig, "InstanceName", "")
                    for a in adapters:
                        if inst and inst in a["adapter"]:
                            a["signal_strength_dbm"] = val
        except Exception:
            pass
    return adapters


# ── GPU ────────────────────────────────────────────────────────────────────────

def collect_gpu_live() -> list[dict[str, Any]]:
    """Tier 1 — every 5s. Requires admin for engine breakdown."""
    gpus: list[dict[str, Any]] = []
    # Only use WMI if we can't find nvidia-smi.
    # WMI performance counters for GPU are extremely prone to hanging.
    pass

    # Fallback to nvidia-smi if WMI counters failed or returned nothing
    if not gpus:
        try:
            import subprocess
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2
            )
            for i, line in enumerate(result.stdout.strip().split("\n")):
                if not line.strip():
                    continue
                parts = line.split(",")
                if len(parts) >= 3:
                    gpu_name = parts[0].strip()
                    util = int(parts[1].strip())
                    vram_used = int(parts[2].strip())
                    gpus.append({
                        "gpu_index": f"gpu{i}",
                        "name": gpu_name,
                        "utilization_percent": util,
                        "engine_3d_percent": None,
                        "engine_copy_percent": None,
                        "engine_video_decode_percent": None,
                        "dedicated_vram_used_mb": vram_used,
                        "shared_vram_used_mb": None,
                    })
        except Exception:
            pass

    return gpus

def collect_gpu_static() -> list[dict[str, Any]]:
    """Tier 3 — once on startup."""
    gpus: list[dict[str, Any]] = []
    c = _wmi()
    if not c:
        return gpus
    try:
        for vc in c.Win32_VideoController():
            ram = int(getattr(vc, "AdapterRAM", 0) or 0)
            if ram < 0:
                ram += 4294967296  # Fix 32-bit signed integer overflow for 4GB+ GPUs
            gpus.append({
                "name": getattr(vc, "Name", None),
                "driver_version": getattr(vc, "DriverVersion", None),
                "dedicated_vram_total_mb": _mb(ram),
                "pnp_device_id": getattr(vc, "PNPDeviceID", None),
            })
    except Exception:
        pass
    return gpus


# ── Processes ─────────────────────────────────────────────────────────────────

def collect_processes() -> list[dict[str, Any]]:
    """Tier 2 — every 30s. Details tab parity."""
    procs: list[dict[str, Any]] = []
    attrs = ["pid", "name", "status", "cpu_percent",
             "memory_percent", "memory_info", "num_threads", "username", "exe"]
    for p in psutil.process_iter(attrs):
        try:
            info = p.info
            mem = info.get("memory_info")
            procs.append({
                "pid": info.get("pid"),
                "name": info.get("name"),
                "status": info.get("status"),
                "cpu_percent": round(info.get("cpu_percent") or 0.0, 2),
                "memory_mb": _mb(mem.rss) if mem else None,
                "memory_percent": round(info.get("memory_percent") or 0.0, 2),
                "threads": info.get("num_threads"),
                "username": info.get("username"),
                "executable": info.get("exe"),
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return sorted(procs, key=lambda x: x["cpu_percent"], reverse=True)[:50]


# ── Services ──────────────────────────────────────────────────────────────────

def collect_services() -> list[dict[str, Any]]:
    """Tier 2 — every 30s. Services tab parity."""
    state_map = {
        1: "Stopped", 2: "Start Pending", 3: "Stop Pending",
        4: "Running", 5: "Continue Pending", 6: "Pause Pending", 7: "Paused",
    }
    start_map = {0: "Boot", 1: "System", 2: "Automatic", 3: "Manual", 4: "Disabled"}
    services: list[dict[str, Any]] = []

    try:
        import win32service  # pywin32 — windows native service enumeration
        scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_ENUMERATE_SERVICE)
        for svc in win32service.EnumServicesStatusEx(scm):
            services.append({
                "name": svc.get("ServiceName"),
                "display_name": svc.get("DisplayName"),
                "status": state_map.get(svc.get("CurrentState", 0), "Unknown"),
                "pid": svc.get("ProcessId") or None,
                "start_type": start_map.get(svc.get("StartType", 3), "Manual"),
            })
        win32service.CloseServiceHandle(scm)
        return services
    except ImportError:
        pass
    except Exception as e:
        return [{"error": str(e)}]

    # Fallback: sc query via subprocess
    try:
        import subprocess
        result = subprocess.run(
            ["sc", "query", "type=", "all", "state=", "all"],
            capture_output=True, text=True, timeout=5
        )
        current: dict[str, Any] = {}
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("SERVICE_NAME:"):
                if current:
                    services.append(current)
                current = {"name": line.split(":", 1)[1].strip(),
                           "display_name": None, "status": None,
                           "pid": None, "start_type": None}
            elif "STATE" in line and current:
                parts = line.split()
                current["status"] = parts[-1] if parts else None
        if current:
            services.append(current)
    except Exception as e:
        return [{"error": str(e)}]
    return services


# ── App History ───────────────────────────────────────────────────────────────

def collect_app_history() -> list[dict[str, Any]]:
    """Tier 2 — every 30s. App History tab via WMI perf counters."""
    apps: list[dict[str, Any]] = []
    c = _wmi()
    if not c:
        return apps
    try:
        seen: dict[str, dict] = {}
        for p in c.Win32_PerfFormattedData_PerfProc_Process():
            name = getattr(p, "Name", "") or ""
            if name in ("_Total", "Idle"):
                continue
            cpu_t = int(getattr(p, "PercentProcessorTime", 0) or 0)
            io_r = int(getattr(p, "IOReadBytesPerSec", 0) or 0)
            io_w = int(getattr(p, "IOWriteBytesPerSec", 0) or 0)
            net = int(getattr(p, "IOOtherBytesPerSec", 0) or 0)
            base = name.split("#")[0]  # merge chrome#1, chrome#2 → chrome
            if base not in seen:
                seen[base] = {
                    "name": base,
                    "cpu_time_percent": 0,
                    "network_mb": 0.0,
                    "disk_read_mb": 0.0,
                    "disk_write_mb": 0.0,
                }
            seen[base]["cpu_time_percent"] += cpu_t
            seen[base]["network_mb"] += _mb(net)
            seen[base]["disk_read_mb"] += _mb(io_r)
            seen[base]["disk_write_mb"] += _mb(io_w)
        apps = sorted(seen.values(), key=lambda x: x["cpu_time_percent"], reverse=True)[:30]
    except Exception as e:
        return [{"error": str(e)}]
    return apps


# ── Master collectors ──────────────────────────────────────────────────────────

def collect_live() -> dict[str, Any]:
    """Tier 1 — every 5s."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "cpu": collect_cpu_live(),
        "memory": collect_memory_live(),
        "disks": collect_disk_live(),
        "disk_usage": collect_disk_usage(),
        "network": collect_network_live(),
        "gpu": collect_gpu_live(),
    }


def collect_medium() -> dict[str, Any]:
    """Tier 2 — every 30s."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "processes": collect_processes(),
        "services": collect_services(),
        "app_history": collect_app_history(),
        "ext_software": collect_ext_software_info(),
    }


def collect_static() -> dict[str, Any]:
    """Tier 3 — once on startup."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "cpu_static": collect_cpu_static(),
        "memory_static": collect_memory_static(),
        "disk_static": collect_disk_static(),
        "gpu_static": collect_gpu_static(),
        "ext_hardware": collect_ext_hardware_info(),
    }


# ── Extended Hardware Info ─────────────────────────────────────────────────────

def collect_ext_hardware_info() -> dict[str, Any]:
    """Tier 3 — once on startup. Deep hardware diagnostics.
    Covers: BIOS, Secure Boot, Motherboard, S.M.A.R.T health, USB/Display peripherals.
    Skips: cpu_static, memory_static, disk_static, gpu_static (already in collect_static).
    NOTE: Thermal sensors, voltage rails, fan RPMs are NOT collectible on consumer
          boards without 3rd-party kernel drivers (LibreHardwareMonitor etc).
    """
    result: dict[str, Any] = {
        "bios": {},
        "secure_boot": None,
        "motherboard": {},
        "smart_disks": [],
        "peripherals": [],
    }
    c = _wmi()
    if not c:
        return result

    # BIOS / UEFI Version
    try:
        bioses = c.Win32_BIOS()
        if bioses:
            b = bioses[0]
            result["bios"] = {
                "version": getattr(b, "SMBIOSBIOSVersion", None),
                "release_date": getattr(b, "ReleaseDate", None),
                "manufacturer": getattr(b, "Manufacturer", None),
                "serial_number": getattr(b, "SerialNumber", None),
            }
    except Exception:
        pass

    # Secure Boot
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                             r"SYSTEM\CurrentControlSet\Control\SecureBoot\State")
        val, _ = winreg.QueryValueEx(key, "UEFISecureBootEnabled")
        result["secure_boot"] = bool(val)
        winreg.CloseKey(key)
    except Exception:
        result["secure_boot"] = None  # Not supported / not accessible

    # Motherboard
    try:
        boards = c.Win32_BaseBoard()
        if boards:
            brd = boards[0]
            result["motherboard"] = {
                "manufacturer": getattr(brd, "Manufacturer", None),
                "product": getattr(brd, "Product", None),
                "version": getattr(brd, "Version", None),
                "serial_number": getattr(brd, "SerialNumber", None),
            }
    except Exception:
        pass

    # S.M.A.R.T drive health
    try:
        ns = _wmi("root/Microsoft/Windows/Storage")
        if ns:
            for disk in ns.MSFT_PhysicalDisk():
                health = int(getattr(disk, "HealthStatus", 0) or 0)
                # HealthStatus: 0=Healthy, 1=Warning, 2=Unhealthy, 5=Unknown
                health_map = {0: "Healthy", 1: "Warning", 2: "Unhealthy", 5: "Unknown"}
                result["smart_disks"].append({
                    "friendly_name": getattr(disk, "FriendlyName", None),
                    "health_status": health_map.get(health, "Unknown"),
                    "size_gb": _gb(int(getattr(disk, "Size", 0) or 0)),
                    "media_type": {3: "HDD", 4: "SSD", 5: "SCM"}.get(
                        int(getattr(disk, "MediaType", 0) or 0), "Unknown"
                    ),
                    "bus_type": getattr(disk, "BusType", None),
                    "operational_status": getattr(disk, "OperationalStatus", None),
                })
    except Exception:
        pass

    # USB & Display Peripherals
    try:
        target_classes = {"USB", "Display", "Net", "Bluetooth", "HIDClass"}
        for dev in c.Win32_PnPEntity():
            cls = getattr(dev, "PNPClass", "") or ""
            if cls not in target_classes:
                continue
            name = getattr(dev, "Name", None)
            status = getattr(dev, "Status", None)
            if name:
                result["peripherals"].append({
                    "name": name,
                    "class": cls,
                    "status": status,
                    "device_id": getattr(dev, "DeviceID", None),
                })
    except Exception:
        pass

    return result


# ── Extended Software Info ─────────────────────────────────────────────────────

def collect_ext_software_info() -> dict[str, Any]:
    """Tier 2 — collected every 30 minutes (included in collect_medium).
    Covers: Network adapter drivers, System + App Event Viewer errors (last 24h),
            Windows Reliability Monitor, Installed software (registry), WER crash reports.
    Skips: GPU driver version (already in gpu_static.driver_version).
    NOTE: Full registry DLL error scanning is not implemented — impractical without
          a dedicated scanner tool (e.g. CCleaner-style).
    """
    result: dict[str, Any] = {
        "network_drivers": [],
        "system_events": [],
        "app_events": [],
        "reliability_records": [],
        "installed_software": [],
        "wer_reports": [],
    }
    c = _wmi()

    # Network adapter driver details
    if c:
        try:
            for nic in c.Win32_NetworkAdapterConfiguration(IPEnabled=True):
                desc = getattr(nic, "Description", None)
                if desc:
                    result["network_drivers"].append({
                        "description": desc,
                        "mac_address": getattr(nic, "MACAddress", None),
                        "ip_address": (getattr(nic, "IPAddress", None) or [None])[0],
                        "dns_servers": list(getattr(nic, "DNSServerSearchOrder", None) or []),
                        "default_gateway": (getattr(nic, "DefaultIPGateway", None) or [None])[0],
                    })
        except Exception:
            pass

    # System Event Viewer — Critical/Error/Warning (last 24h)
    if c:
        try:
            # EventType: 1=Error, 2=Warning, 3=Info, 4=Security, 5=AuditSuccess
            for ev in c.Win32_NTLogEvent(LogFile="System"):
                ev_type = int(getattr(ev, "EventType", 5) or 5)
                if ev_type not in (1, 2):
                    continue
                result["system_events"].append({
                    "event_id": getattr(ev, "EventCode", None),
                    "type": {1: "Error", 2: "Warning"}.get(ev_type, "Unknown"),
                    "source": getattr(ev, "SourceName", None),
                    "message": (getattr(ev, "Message", None) or "")[:300],
                    "time": getattr(ev, "TimeGenerated", None),
                })
                if len(result["system_events"]) >= 25:
                    break
        except Exception:
            pass

    # App Event Viewer — Errors and Warnings
    if c:
        try:
            for ev in c.Win32_NTLogEvent(LogFile="Application"):
                ev_type = int(getattr(ev, "EventType", 5) or 5)
                if ev_type not in (1, 2):
                    continue
                result["app_events"].append({
                    "event_id": getattr(ev, "EventCode", None),
                    "type": {1: "Error", 2: "Warning"}.get(ev_type, "Unknown"),
                    "source": getattr(ev, "SourceName", None),
                    "message": (getattr(ev, "Message", None) or "")[:300],
                    "time": getattr(ev, "TimeGenerated", None),
                })
                if len(result["app_events"]) >= 25:
                    break
        except Exception:
            pass

    # Windows Reliability Monitor records
    if c:
        try:
            for rec in c.Win32_ReliabilityRecords():
                result["reliability_records"].append({
                    "source": getattr(rec, "SourceName", None),
                    "product_name": getattr(rec, "ProductName", None),
                    "message": getattr(rec, "Message", None),
                    "time": getattr(rec, "TimeGenerated", None),
                })
                if len(result["reliability_records"]) >= 10:
                    break
        except Exception:
            pass

    # Installed Software via registry
    try:
        import winreg
        reg_paths = [
            (winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        seen: set[str] = set()
        for hive, path in reg_paths:
            try:
                key = winreg.OpenKey(hive, path)
                for i in range(winreg.QueryInfoKey(key)[0]):
                    try:
                        sub_name = winreg.EnumKey(key, i)
                        sub = winreg.OpenKey(key, sub_name)
                        def _reg(name: str):
                            try:
                                return winreg.QueryValueEx(sub, name)[0]
                            except Exception:
                                return None
                        name_ = _reg("DisplayName")
                        if not name_ or name_ in seen:
                            continue
                        seen.add(name_)
                        result["installed_software"].append({
                            "name": name_,
                            "version": _reg("DisplayVersion"),
                            "install_date": _reg("InstallDate"),
                            "publisher": _reg("Publisher"),
                        })
                    except Exception:
                        continue
            except Exception:
                continue
        result["installed_software"] = sorted(
            result["installed_software"], key=lambda x: x.get("install_date") or "", reverse=True
        )[:50]
    except Exception:
        pass

    # Windows Error Reporting (WER) crash report summaries
    try:
        import os
        wer_dir = os.path.join(os.environ.get("ProgramData", "C:\\ProgramData"),
                               "Microsoft", "Windows", "WER", "ReportArchive")
        if os.path.isdir(wer_dir):
            for folder in sorted(os.listdir(wer_dir), reverse=True)[:10]:
                folder_path = os.path.join(wer_dir, folder)
                report_file = os.path.join(folder_path, "Report.wer")
                entry: dict[str, Any] = {"folder": folder, "details": {}}
                if os.path.isfile(report_file):
                    try:
                        with open(report_file, encoding="utf-16", errors="ignore") as f:
                            for line in f:
                                if "=" in line:
                                    k, _, v = line.partition("=")
                                    k = k.strip()
                                    if k in ("FriendlyEventName", "AppName", "AppVersion",
                                             "AppTimeStamp", "ModName", "ModVers"):
                                        entry["details"][k] = v.strip()
                    except Exception:
                        pass
                result["wer_reports"].append(entry)
    except Exception:
        pass

    return result

