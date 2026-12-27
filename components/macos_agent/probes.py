"""Read-only macOS probes. Never treat missing data as a passing security check."""

from __future__ import annotations

import ctypes as ct
import json
import os
import platform
import plistlib
import re
import socket
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from xml.parsers.expat import ExpatError

import psutil

GIB = 1024**3
PROBE_ERRORS = (
    OSError,
    ValueError,
    IndexError,
    KeyError,
    TypeError,
    ImportError,
    subprocess.SubprocessError,
    psutil.Error,
    plistlib.InvalidFileException,
    ExpatError,
    AttributeError,
)


def command(*args: str, timeout: int = 5) -> str:
    """Use absolute executable paths and discard stderr, which can include private data."""
    result = subprocess.run(
        args,
        check=True,
        stdout=subprocess.DEVNULL
        if args[0] == "/usr/bin/shortcuts"
        else subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
    )
    return (result.stdout or "").strip()


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def media_library(camera):
    framework = "CoreMediaIO" if camera else "CoreAudio"
    return ct.CDLL(f"/System/Library/Frameworks/{framework}.framework/{framework}")


def media_address(selector, scope=b"glob", element=0):
    return (ct.c_uint32 * 3)(
        int.from_bytes(selector, "big"), int.from_bytes(scope, "big"), element
    )


def media_read(camera, device, selector):
    """Read UInt32 properties from CoreMediaIO or CoreAudio."""
    library = media_library(camera)
    prefix = "CMIO" if camera else "Audio"
    size_fn = getattr(library, prefix + "ObjectGetPropertyDataSize")
    data_fn = getattr(library, prefix + "ObjectGetPropertyData")
    address = media_address(selector)
    size = ct.c_uint32()
    if (
        size_fn(device, address, 0, None, ct.byref(size))
        or size.value > 4096
        or size.value % 4
    ):
        raise OSError("Media property unavailable")
    data = (ct.c_uint32 * (size.value // 4))()
    args = (device, address, 0, None)
    if camera:
        args += (size.value,)
    if data_fn(*args, ct.byref(size), data):
        raise OSError("Media device unavailable")
    return list(data)[: size.value // 4]


def _media_active(camera: bool) -> bool | None:
    """Read device running flags only. No audio/video streams are opened."""
    devices = [d for d in media_read(camera, 1, b"dev#" if camera else b"dIn ") if d]
    if not devices:
        return None
    return any(media_read(camera, device, b"gone")[0] for device in devices)


def _session():
    import Quartz

    session = Quartz.CGSessionCopyCurrentDictionary()
    if session is None:
        return {}
    return {
        "screen_locked": bool(session.get("CGSSessionScreenIsLocked", False)),
        "console_user": session.get("kCGSSessionUserNameKey"),
    }


def _idle_time():
    import Quartz

    return int(Quartz.CGEventSourceSecondsSinceLastEventType(0, 0xFFFFFFFF))


def _frontmost():
    from AppKit import NSWorkspace

    return NSWorkspace.sharedWorkspace().frontmostApplication().localizedName()


def _network():
    route = command("/sbin/route", "-n", "get", "default")
    match = re.search(r"^\s*interface:\s*(\S+)", route, re.MULTILINE)
    if not match:
        return {}
    name = match[1]
    addrs = psutil.net_if_addrs().get(name, [])
    return {
        "network_interface": name,
        "ip_address": next(
            (a.address for a in addrs if a.family == socket.AF_INET), None
        ),
    }


def _battery():
    rows = plistlib.loads(
        command("/usr/sbin/ioreg", "-r", "-c", "AppleSmartBattery", "-a").encode()
    )
    if not rows:
        return {}
    battery = rows[0]
    capacity = (
        battery["CurrentCapacity"] * 100 / battery["MaxCapacity"]
        if battery.get("MaxCapacity")
        else None
    )
    return {
        "battery_level": capacity,
        "charging": battery.get("IsCharging"),
        "external_power": battery.get("ExternalConnected"),
    }


def _volume():
    line = command(
        "/usr/bin/osascript",
        "-e",
        "set v to get volume settings",
        "-e",
        "return {output volume of v, output muted of v}",
    )
    volume, muted = line.lower().split(", ")
    return {
        "volume_level": int(volume) if volume.isdecimal() else None,
        "muted": {"true": True, "false": False}.get(muted),
    }


def _collect(wanted, probes):
    result = {}
    for keys, probe in probes:
        names = keys.split()
        if not wanted.intersection(names):
            continue
        try:
            value = probe()
            if isinstance(value, dict):
                result.update({k: v for k, v in value.items() if k in wanted})
            else:
                result[names[0]] = value
        except PROBE_ERRORS:
            # One missing permission/device does not invalidate unrelated sensors.
            pass
    return result


def disk_free():
    return psutil.disk_usage("/").free / GIB


def live(fields):
    return _collect(
        set(fields),
        [
            ("cpu_usage", lambda: psutil.cpu_percent(interval=0.2)),
            ("memory_usage", lambda: psutil.virtual_memory().percent),
            ("load_average", lambda: os.getloadavg()[0]),
            ("disk_free", disk_free),
            ("disk_usage", lambda: psutil.disk_usage("/").percent),
            ("uptime", lambda: int(time.time() - psutil.boot_time())),
            ("idle_time", _idle_time),
            ("screen_locked console_user", _session),
            ("active_app", _frontmost),
            ("network_interface ip_address", _network),
            ("battery_level external_power charging", _battery),
            ("volume_level muted", _volume),
            ("microphone_active", lambda: _media_active(False)),
            ("camera_active", lambda: _media_active(True)),
        ],
    )


def _profiler(kind):
    return json.loads(command("/usr/sbin/system_profiler", "-json", kind, timeout=10))[
        kind
    ][0]


def _power():
    info = _profiler("SPPowerDataType")["sppower_battery_health_info"]
    health = re.search(r"\d+", info.get("sppower_battery_health_maximum_capacity", ""))
    return {
        "battery_cycles": info.get("sppower_battery_cycle_count"),
        "battery_condition": info.get("sppower_battery_health"),
        "battery_health": int(health[0]) if health else None,
    }


def _updates():
    with Path("/Library/Preferences/com.apple.SoftwareUpdate.plist").open(
        "rb"
    ) as stream:
        prefs = plistlib.load(stream)
    when = prefs.get("LastSuccessfulMSUScanDate") or prefs.get("LastSuccessfulDate")
    updates = prefs.get("RecommendedUpdates")
    return {
        "pending_updates": len(updates) if isinstance(updates, list) else None,
        "last_update_scan": when.replace(tzinfo=timezone.utc).isoformat()
        if isinstance(when, datetime)
        else None,
    }


def _backup():
    path = command("/usr/bin/tmutil", "latestbackup", "-t", timeout=8)
    match = re.search(r"\d{4}-\d{2}-\d{2}-\d{6}", path)
    return match[0] if match else None


# Require positive evidence for either state. Unknown OS output isn't "off".
CHECKS = {
    "filevault": (
        ("/usr/bin/fdesetup", "status"),
        r"^filevault is on\.",
        r"^filevault is off\.",
    ),
    "gatekeeper": (
        ("/usr/sbin/spctl", "--status"),
        r"^assessments enabled$",
        r"^assessments disabled$",
    ),
    "sip": (
        ("/usr/bin/csrutil", "status"),
        r"status: enabled\.$",
        r"status: disabled\.$",
    ),
    "firewall": (
        ("/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"),
        r"state = [12]\)",
        r"state = 0\)",
    ),
    "automatic_checks": (
        ("/usr/sbin/softwareupdate", "--schedule"),
        r"checking for updates is turned on",
        r"checking for updates is turned off",
    ),
}


def _check(key):
    args, positive, negative = CHECKS[key]
    output = command(*args).lower()
    if re.search(positive, output):
        return True
    if re.search(negative, output):
        return False
    return None


def _enrollment():
    status = command("/usr/bin/profiles", "status", "-type", "enrollment")
    result = {}
    for label, key in (
        ("MDM enrollment", "mdm_enrolled"),
        ("Enrolled via DEP", "automatic_enrollment"),
    ):
        match = re.search(
            rf"^{label}:\s*(Yes|No)\b", status, re.IGNORECASE | re.MULTILINE
        )
        if match:
            result[key] = match[1].lower() == "yes"
    return result


def profiles():
    xml = command(
        "/usr/bin/profiles", "list", "-type", "configuration", "-output", "stdout-xml"
    )
    groups = plistlib.loads(xml.encode())
    if not isinstance(groups, dict) or not all(
        isinstance(v, list) for v in groups.values()
    ):
        raise ValueError("Unrecognized profile list")
    return sorted(
        item["ProfileIdentifier"] for group in groups.values() for item in group
    )


def inventory(fields):
    return _collect(
        set(fields),
        [
            (
                "computer_name",
                lambda: command("/usr/sbin/scutil", "--get", "ComputerName"),
            ),
            ("model", lambda: command("/usr/sbin/sysctl", "-n", "hw.model")),
            (
                "processor",
                lambda: command("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"),
            ),
            ("serial_number", lambda: _profiler("SPHardwareDataType")["serial_number"]),
            ("os_version", lambda: command("/usr/bin/sw_vers", "-productVersion")),
            ("os_build", lambda: command("/usr/bin/sw_vers", "-buildVersion")),
            ("architecture", platform.machine),
            ("cpu_cores", lambda: psutil.cpu_count(logical=False)),
            ("memory_total", lambda: psutil.virtual_memory().total / GIB),
            ("disk_total", lambda: psutil.disk_usage("/").total / GIB),
            ("disk_free", disk_free),
            ("battery_cycles battery_condition battery_health", _power),
            ("last_update_scan pending_updates", _updates),
            ("last_backup", _backup),
            ("mdm_enrolled automatic_enrollment", _enrollment),
            *((key, lambda key=key: _check(key)) for key in CHECKS),
        ],
    )
