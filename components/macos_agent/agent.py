"""Run the ESPHome host's event listener or one inventory, telemetry or action job."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import policy, probes
else:
    # The host uses Python -I. Import siblings only from the compiled-in checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import policy
    import probes

COMMANDS = {
    "sleep_display": ("/usr/bin/pmset", "displaysleepnow"),
    "sleep_mac": ("/usr/bin/pmset", "sleepnow"),
    "lock_screen": (
        "/usr/bin/osascript",
        "-e",
        'tell application "System Events" to keystroke "q" using {control down, command down}',
    ),
    "open_updates": (
        "/usr/bin/open",
        "x-apple.systempreferences:com.apple.Software-Update-Settings.extension",
    ),
    "start_backup": ("/usr/bin/tmutil", "startbackup", "--auto"),
    "mute": ("/usr/bin/osascript", "-e", "set volume output muted true"),
    "unmute": ("/usr/bin/osascript", "-e", "set volume output muted false"),
}


def private_dir(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = directory.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
    ):
        raise PermissionError("Expected private directory owned by the agent user")
    return directory


def save(directory, name, data):
    private_dir(directory)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
        try:
            json.dump(data, out, ensure_ascii=False, allow_nan=False, indent=2)
            out.flush()
            os.replace(out.name, directory / name)
        finally:
            Path(out.name).unlink(missing_ok=True)


def audit(directory, event):
    path = private_dir(directory) / "audit.jsonl"
    if path.exists() and path.lstat().st_size >= 1024 * 1024:
        path.replace(directory / "audit.previous.jsonl")
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as out:
        out.write(json.dumps({"time": probes.stamp(), **event}) + "\n")


def remediate(rules, directory, checks, scheduled):
    """Only automatic check-ins may trigger a preselected local Shortcut."""
    if "remediation_shortcut" not in rules:
        return "Disabled"
    if not checks or None in checks.values():
        return "Incomplete checks"
    if all(checks.values()):
        return "Not needed"
    if not scheduled:
        return "Manual check only"
    if os.geteuid() == 0:
        return "Requires user session"
    private_dir(directory)
    timestamp = directory / "remediation.json"
    if timestamp.exists():
        last = json.loads(timestamp.read_text())["attempt"]
        if time.time() - last < rules["cooldown_hours"] * 3600:
            return "Cooldown"
    # Record before launch to avoid loops after errors, crashes or reboots.
    save(directory, timestamp.name, {"attempt": time.time()})
    try:
        probes.command(
            "/usr/bin/shortcuts", "run", rules["remediation_shortcut"], timeout=20
        )
    except probes.PROBE_ERRORS:
        return "Shortcut failed"
    return "Shortcut ran, verify next check"


def check_in(settings, directory, scheduled, event):
    rules = settings["policy"]
    wanted = set(settings["inventory"])
    wanted.update(
        k.removeprefix("require_")
        for k, v in rules.items()
        if k.startswith("require_") and v
    )
    if "minimum_os" in rules:
        wanted.add("os_version")
    if "minimum_free_gib" in rules:
        wanted.add("disk_free")
    facts = probes.inventory(wanted)
    details = {}
    if "apps_installed" in wanted or settings["save_inventory"]:
        apps = policy.catalog()
        facts["apps_installed"] = len(apps)
        details["software"] = apps
    profiles = None
    if (
        "profiles_installed" in wanted
        or rules.get("required_profiles")
        or settings["save_inventory"]
    ):
        try:
            profiles = probes.profiles()
            facts["profiles_installed"] = len(profiles)
            details["profiles"] = profiles
        except probes.PROBE_ERRORS:
            pass
    checks = policy.evaluate(rules, settings["applications"], facts, profiles)
    facts["remediation_status"] = remediate(rules, directory, checks, scheduled)
    event.update(compliant=facts["compliant"], remediation=facts["remediation_status"])
    facts["last_check_in"] = probes.stamp()
    if settings["save_inventory"]:
        save(
            directory,
            "inventory.json",
            {"node": settings["node"], "facts": facts, "checks": checks, **details},
        )
    if scheduled and rules.get("notify_on_failure") and facts["compliant"] is False:
        try:
            probes.command(
                "/usr/bin/osascript",
                "-e",
                'display notification "Review the policy status in Home Assistant." with title "Mac compliance check failed"',
            )
        except probes.PROBE_ERRORS:
            pass
    # Raw inventory, individual profile IDs, and unconfigured probes stay local.
    visible = set(settings["inventory"])
    return {k: v for k, v in facts.items() if k in visible or k.startswith("app_")}


def offer_package(spec, directory):
    """Copy to a private staging file, verify the pinned bytes, then ask Installer."""
    source = Path(spec["path"])
    if source.suffix != ".pkg" or not source.is_absolute() or not source.is_file():
        raise ValueError("Invalid installer")
    private_dir(directory)
    with tempfile.NamedTemporaryFile(dir=directory, suffix=".pkg", delete=False) as out:
        tmp = Path(out.name)
        try:
            with source.open("rb") as stream:
                shutil.copyfileobj(stream, out)
            out.flush()
            with tmp.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != spec["sha256"].lower():
                raise ValueError("Package checksum mismatch")
            probes.command(
                "/usr/sbin/pkgutil", "--check-signature", str(tmp), timeout=10
            )
            probes.command(
                "/usr/sbin/spctl", "--assess", "--type", "install", str(tmp), timeout=15
            )
            stage = directory / f"{digest}.pkg"
            tmp.replace(stage)
        finally:
            tmp.unlink(missing_ok=True)
    probes.command("/usr/bin/open", "-b", "com.apple.installer", str(stage))


def perform(settings, directory, operation, value):
    """All actions map to fixed local configuration. No client-supplied commands."""
    if operation not in settings["actions"] or os.geteuid() == 0:
        raise PermissionError("Action unavailable")
    spec = settings["actions"][operation]
    if operation == "volume":
        if type(value) is not int or not 0 <= value <= 100:
            raise ValueError("Invalid output volume")
        probes.command("/usr/bin/osascript", "-e", f"set volume output volume {value}")
    elif operation in COMMANDS:
        probes.command(*COMMANDS[operation])
    elif operation in ("restart", "shutdown"):
        action = "restart" if operation == "restart" else "shut down"
        script = (
            f'display dialog "Home Assistant requests that this Mac {action}." '
            'buttons {"Cancel", "Approve"} default button "Cancel" cancel button "Cancel" giving up after 25\n'
            f'if button returned of result is "Approve" then\n'
            f'tell application "System Events" to {action}\nelse\nerror number -128\nend if'
        )
        probes.command("/usr/bin/osascript", "-e", script, timeout=35)
    elif (
        operation.startswith("shortcut_")
        and spec["shortcut"]
        and not spec["shortcut"].startswith("-")
    ):
        probes.command("/usr/bin/shortcuts", "run", spec["shortcut"], timeout=45)
    elif operation.startswith("launch_"):
        application = Path(spec["path"])
        if (
            not application.is_absolute()
            or application.suffix != ".app"
            or not application.is_dir()
        ):
            raise ValueError("Invalid application")
        probes.command("/usr/bin/open", str(application))
    elif operation.startswith("install_"):
        offer_package(spec, directory)
        return "Installer opened for local approval"
    else:
        raise ValueError("Unsupported operation")
    return f"{operation} requested"


def run(settings, operation, value, directory):
    event = {"operation": operation}
    values = {}
    record = settings["audit"] and operation != "live"
    try:
        if operation == "live":
            values = probes.live(settings["live"])
            message = "Live readings collected"
        elif operation == "inventory" or (
            operation == "refresh" and "refresh" in settings["actions"]
        ):
            values = check_in(settings, directory, operation == "inventory", event)
            message = "Inventory refreshed"
        else:
            if record:
                audit(directory, {**event, "stage": "requested"})
            message = perform(settings, directory, operation, value)
        ok = True
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        # Never pass through command output, Shortcut results or exception details.
        ok = False
        message = f"{operation} failed ({type(exc).__name__})"
    if record:
        try:
            audit(directory, {**event, "ok": ok, "message": message})
        except OSError:
            ok = False
            message = f"{operation} audit failed"
    values = {k: v[:240] if isinstance(v, str) else v for k, v in values.items()}
    return {"operation": operation, "values": values, "ok": ok, "message": message}


def main():
    if sys.platform != "darwin" or len(sys.argv) != 4:
        raise SystemExit(
            "This helper requires macOS and an ESPHome agent configuration"
        )
    os.umask(0o077)
    settings = json.loads(sys.argv[1])
    if sys.argv[2] == "watch":
        from events import watch

        watch(settings, probes)
        return
    directory = (
        Path.home() / "Library/Application Support/ESPHome Mac" / settings["node"]
    )
    result = run(settings, sys.argv[2], int(sys.argv[3]), directory)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
