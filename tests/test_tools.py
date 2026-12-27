"""Exercise provisioning and launchd updates without touching a real user service."""

import base64
import os
import plistlib
import subprocess

import pytest
import yaml

from tools import initialize, service


def test_new_identity_once(tmp_path):
    path = tmp_path / "secrets.yaml"
    initialize.initialize(path)
    data = yaml.safe_load(path.read_text())
    assert len(base64.b64decode(data["mac_api_key"])) == 32
    assert data["mac_identity"].startswith("02:")
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        initialize.initialize(path)
    assert yaml.safe_load(path.read_text()) == data


def test_install_and_rollback(tmp_path, monkeypatch):
    from esphome import config as esphome_config
    from esphome import core

    config = tmp_path / "mac.yaml"
    config.touch()
    program = tmp_path / "service" / "program"
    plist = tmp_path / "LaunchAgents" / "agent.plist"
    plist.parent.mkdir()
    compiled = tmp_path / "compiled"
    compiled.write_bytes(b"v1")
    monkeypatch.setattr(core, "CORE", type("Core", (), {"firmware_bin": compiled}))
    monkeypatch.setattr(
        esphome_config,
        "read_config",
        lambda _: {"macos_agent": {}, "api": {"port": 6053}},
    )
    monkeypatch.setattr(service, "PLIST", plist)
    monkeypatch.setattr(service, "PROGRAM", program)
    monkeypatch.setattr(service, "loaded", lambda: plist.exists())
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: None)
    events = []

    def launch(action, *args, **kwargs):
        events.append(action)
        if action == "bootstrap" and program.read_bytes() == b"v2":
            raise subprocess.CalledProcessError(1, "bootstrap")

    monkeypatch.setattr(service, "launch", launch)
    service.install(config)
    assert program.read_bytes() == b"v1"
    assert os.access(program, os.X_OK)
    original = plist.read_bytes()
    assert plistlib.loads(original)["ProgramArguments"] == [str(program)]
    compiled.write_bytes(b"v2")
    with pytest.raises(subprocess.CalledProcessError):
        service.install(config)
    assert events == ["bootstrap", "bootout", "bootstrap", "bootstrap"]
    assert plist.read_bytes() == original
    assert program.read_bytes() == b"v1"
