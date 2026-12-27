"""Application inventory and three-valued Mac compliance evaluation."""

import plistlib
import stat
from pathlib import Path
from xml.parsers.expat import ExpatError

from packaging.version import InvalidVersion, Version


def at_least(value, minimum):
    if not value:
        return None
    try:
        return Version(value) >= Version(minimum)
    except InvalidVersion:
        return None


def application(path: Path):
    """Distinguish a missing bundle from an unreadable or incomplete bundle."""
    try:
        if not stat.S_ISDIR(path.stat().st_mode):
            return False, None, None
    except FileNotFoundError:
        return False, None, None
    except OSError:
        return None, None, None
    try:
        with (path / "Contents" / "Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
        if not isinstance(info, dict):
            return None, None, None
        version = info.get("CFBundleShortVersionString") or info.get("CFBundleVersion")
        bundle = info.get("CFBundleIdentifier")
        return True, str(version) if version else None, str(bundle) if bundle else None
    except (
        OSError,
        ValueError,
        TypeError,
        OverflowError,
        ExpatError,
        plistlib.InvalidFileException,
    ):
        return None, None, None


def catalog():
    """Only enumerate standard app folders and their Utilities subfolders."""
    rows = []
    for root in (
        Path("/Applications"),
        Path("/System/Applications"),
        Path.home() / "Applications",
    ):
        for folder in (root, root / "Utilities"):
            for path in sorted(folder.glob("*.app")):
                _, version, bundle = application(path)
                rows.append({"name": path.stem, "bundle": bundle, "version": version})
    return rows


def app_check(spec, installed, version):
    if installed is None:
        return None
    if spec["requirement"] == "forbidden":
        return not installed
    if not installed:
        return spec["requirement"] == "optional"
    if "minimum_version" in spec:
        return at_least(version, spec["minimum_version"])
    return True


def evaluate(policy, apps, facts, profile_ids):
    """Return all findings locally, with a compact HA summary for automation."""
    checks = {}
    for key, enabled in policy.items():
        if key.startswith("require_") and enabled:
            field = key.removeprefix("require_")
            checks[field] = facts.get(field)
    if "minimum_os" in policy:
        checks["os_version"] = at_least(facts.get("os_version"), policy["minimum_os"])
    if "minimum_free_gib" in policy:
        free = facts.get("disk_free")
        checks["disk_free"] = (
            None if free is None else free >= policy["minimum_free_gib"]
        )
    for index, identifier in enumerate(policy.get("required_profiles", [])):
        checks[f"profile_{index}"] = (
            None if profile_ids is None else identifier in profile_ids
        )
    for index, spec in enumerate(apps):
        prefix = f"app_{index}"
        installed, version, _ = application(Path(spec["path"]))
        status = app_check(spec, installed, version)
        facts.update(
            {
                prefix + "_installed": installed,
                prefix + "_version": version,
                prefix + "_compliant": status,
            }
        )
        if spec["requirement"] != "optional" or "minimum_version" in spec:
            checks[prefix] = status

    failed = [key for key, result in checks.items() if result is False]
    unknown = [key for key, result in checks.items() if result is None]
    facts["compliant"] = False if failed else None if unknown or not checks else True
    parts = []
    if failed:
        parts.append("Failed " + ", ".join(failed))
    if unknown:
        parts.append("Unknown " + ", ".join(unknown))
    facts["policy_status"] = " / ".join(parts) or (
        "Compliant" if checks else "No rules configured"
    )
    return checks
