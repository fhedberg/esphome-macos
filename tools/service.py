"""Install, inspect, or remove one per-user ESPHome Mac login service."""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LABEL = "io.esphome.macos-agent"
DOMAIN = f"gui/{os.getuid()}"
HOME = Path.home()
PLIST = HOME / "Library/LaunchAgents" / f"{LABEL}.plist"
PROGRAM = HOME / "Library/Application Support/ESPHome Mac/service/program"


def definition():
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [str(PROGRAM)],
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "ProcessType": "Background",
            "Umask": 0o077,
            "EnvironmentVariables": {"HOME": str(HOME)},
        }
    )


def launch(*args, check=True):
    return (
        subprocess.run(
            ["/bin/launchctl", *args],
            check=check,
            stdout=subprocess.DEVNULL,
            stderr=None if check else subprocess.DEVNULL,
        ).returncode
        == 0
    )


def loaded():
    return launch("print", f"{DOMAIN}/{LABEL}", check=False)


def install(config):
    from esphome.config import read_config
    from esphome.core import CORE

    CORE.config_path = config.resolve()
    CORE.config = read_config({})
    if not CORE.config or "macos_agent" not in CORE.config:
        raise SystemExit("Supply an encrypted macos_agent YAML file.")
    subprocess.run(
        [sys.executable, "-m", "esphome", "compile", str(CORE.config_path)], check=True
    )
    source = CORE.firmware_bin
    PROGRAM.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROGRAM.parent) as tmp:
        stage = Path(tmp) / "program"
        shutil.copyfile(source, stage)
        stage.chmod(0o700)
        job = Path(tmp) / PLIST.name
        job.write_bytes(definition())
        subprocess.run(["/usr/bin/plutil", "-lint", str(job)], check=True)
        previous = PLIST.read_bytes() if PLIST.exists() else None
        running = loaded()
        if running:
            launch("bootout", f"{DOMAIN}/{LABEL}")
        backup = Path(tmp) / "previous"
        if PROGRAM.exists():
            PROGRAM.replace(backup)
        try:
            stage.replace(PROGRAM)
            job.replace(PLIST)
            launch("bootstrap", DOMAIN, str(PLIST))
        except (OSError, subprocess.SubprocessError):
            PROGRAM.unlink(missing_ok=True)
            if backup.exists():
                backup.replace(PROGRAM)
            if previous is not None:
                PLIST.write_bytes(previous)
                if running:
                    launch("bootstrap", DOMAIN, str(PLIST), check=False)
            else:
                PLIST.unlink(missing_ok=True)
            raise
    print(
        f"Loaded {LABEL} for the current login. API port {CORE.config['api']['port']}."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("install").add_argument("config", type=Path)
    for action in ("status", "uninstall", "preview"):
        commands.add_parser(action)
    args = parser.parse_args()
    if args.action == "preview":
        sys.stdout.buffer.write(definition())
        return
    if sys.platform != "darwin" or os.geteuid() == 0:
        parser.error("Use a regular macOS login without sudo.")
    os.umask(0o077)
    if args.action == "status":
        print(f"{LABEL} is " + ("loaded" if loaded() else "not loaded"))
        return
    if (
        PLIST.is_symlink()
        or PROGRAM.is_symlink()
        or (PLIST.exists() and PLIST.read_bytes() != definition())
    ):
        parser.error(
            f"Existing files differ from this service. Inspect {PLIST} and {PROGRAM}."
        )
    if args.action == "install":
        install(args.config)
    elif PLIST.exists():
        if loaded():
            launch("bootout", f"{DOMAIN}/{LABEL}")
        PLIST.unlink()
        PROGRAM.unlink(missing_ok=True)
        print("Service removed. Kept local records, repository, and keys.")


if __name__ == "__main__":
    main()
