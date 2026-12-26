"""Test external components against an untouched upstream ESPHome snapshot."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("--unit-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    revision = json.loads((root / "UPSTREAM.json").read_text())["commit"]
    upstream = args.upstream.resolve()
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
        environment.setdefault("ESPHOME_DEFAULT_COMPILE_PROCESS_LIMIT", "4")
        targets = ["tests/unit_tests/components/host_ble"]
        if not args.unit_only:
            targets.append("tests/integration/test_host_ble_proxy.py")
        return subprocess.run(
            [sys.executable, "-m", "pytest", "--no-cov", "-q", *targets],
            cwd=scratch,
            env=environment,
            check=False,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
