"""Test external components against an untouched upstream ESPHome snapshot."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--unit-only", action="store_true")
    mode.add_argument(
        "--live-scan",
        action="store_true",
        help="Use the Mac's radio for the advertisement-only test. GATT stays simulated.",
    )
    mode.add_argument(
        "--live-agent",
        action="store_true",
        help="Run the real read-only macOS agent smoke test.",
    )
    args = parser.parse_args()
    if (args.live_scan or args.live_agent) and sys.platform != "darwin":
        parser.error("Live checks require macOS")
    root = Path(__file__).resolve().parents[1]
    revision = json.loads((root / "UPSTREAM.json").read_text())["commit"]
    upstream = args.upstream.resolve()
    if subprocess.run(
        ["git", "-C", str(upstream), "cat-file", "-e", f"{revision}^{{commit}}"],
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode:
        parser.error(
            f"{upstream} does not contain ESPHome commit {revision}. "
            "Fetch the pinned revision as described in CONTRIBUTING.md."
        )
    with tempfile.TemporaryDirectory(prefix="esphome-macos-test-") as temporary:
        scratch = Path(temporary)
        with subprocess.Popen(
            ["git", "-C", str(upstream), "archive", revision],
            stdout=subprocess.PIPE,
        ) as process:
            with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                archive.extractall(scratch, filter="data")
            if process.wait() != 0:
                raise RuntimeError(f"Cannot archive upstream commit {revision}")
        shutil.copytree(root / "tests", scratch / "tests", dirs_exist_ok=True)
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(scratch)
        environment["ESPHOME_MACOS_COMPONENTS"] = str(root / "components")
        environment["ESPHOME_MACOS_LIVE_SCAN"] = "1" if args.live_scan else "0"
        environment.setdefault("ESPHOME_DEFAULT_COMPILE_PROCESS_LIMIT", "4")
        targets = [
            "tests/unit_tests/components/host_ble",
            "tests/unit_tests/components/macos_agent",
        ]
        if args.live_agent:
            targets.append("tests/integration/test_macos_agent_live.py")
        elif not args.unit_only:
            targets.append("tests/integration/test_host_ble_proxy.py")
            targets.append("tests/integration/test_macos_agent.py")
        return subprocess.run(
            [sys.executable, "-m", "pytest", "--no-cov", "-q", *targets],
            cwd=scratch,
            env=environment,
            check=False,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
