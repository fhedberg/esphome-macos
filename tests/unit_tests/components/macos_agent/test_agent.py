"""Policy results, enrollment visibility and the local command boundary."""

import hashlib
import json
import os
import plistlib
import subprocess

import pytest
from esphome import config_validation as cv
from esphome.components import macos_agent
from esphome.components.macos_agent import agent, policy, probes


@pytest.fixture
def config():
    return {
        "node": "office",
        "policy": {"minimum_os": "15.9", "require_filevault": True},
        "inventory": ["compliant", "policy_status", "model"],
        "applications": [],
        "live": [],
        "save_inventory": False,
        "actions": {"refresh": {}, "volume": {}},
        "audit": True,
    }


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"os_version": "15.10", "filevault": True}, True),
        ({"os_version": "15.7", "filevault": True}, False),
        ({"os_version": "15.10"}, None),
        ({"os_version": "beta", "filevault": True}, None),
        ({"filevault": False}, False),
    ],
)
def test_compliance(config, facts, expected):
    policy.evaluate(config["policy"], [], facts, None)
    assert facts["compliant"] is expected


def test_profile_visibility_and_disk():
    rules = {"required_profiles": ["org.work"], "minimum_free_gib": 10}
    facts = {"disk_free": 10}
    for profiles, expected in [(None, None), ([], False), (["org.work"], True)]:
        policy.evaluate(rules, [], facts, profiles)
        assert facts["compliant"] is expected
    policy.evaluate({}, [], facts, None)
    assert facts["compliant"] is None


def test_application(tmp_path):
    path = tmp_path / "Photo Editor.app"
    app = {"path": str(path), "requirement": "required", "minimum_version": "1.9"}
    facts = {}
    policy.evaluate({}, [app], facts, None)
    assert facts["compliant"] is False
    (path / "Contents").mkdir(parents=True)
    policy.evaluate({}, [app], facts, None)
    assert facts["compliant"] is None
    (path / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleShortVersionString": "1.10"})
    )
    policy.evaluate({}, [app], facts, None)
    assert facts["compliant"] is True
    assert facts["app_0_version"] == "1.10"
    assert policy.app_check({"requirement": "forbidden"}, True, None) is False
    assert policy.app_check({"requirement": "optional"}, False, None) is True


def test_security_probes(monkeypatch):
    def output(tool, *args, **kwargs):
        if tool.endswith("profiles"):
            return "Enrolled via DEP: No\nMDM enrollment: Yes (User Approved)"
        if tool.endswith("socketfilterfw"):
            return "Firewall is enabled. (State = 1)"
        if tool.endswith("fdesetup"):
            raise subprocess.TimeoutExpired(tool, 5)
        return "unexpected output"

    monkeypatch.setattr(probes, "command", output)
    facts = probes.inventory(
        ["automatic_enrollment", "mdm_enrolled", "firewall", "sip", "filevault"]
    )
    assert facts == {
        "automatic_enrollment": False,
        "mdm_enrolled": True,
        "firewall": True,
        "sip": None,
    }


def test_local_report_and_audit(tmp_path, monkeypatch, config):
    config["save_inventory"] = True
    directory = tmp_path / "agent"
    monkeypatch.setattr(policy, "catalog", lambda: [{"name": "Private App"}])
    monkeypatch.setattr(probes, "profiles", lambda: ["private.profile"])
    monkeypatch.setattr(
        probes,
        "inventory",
        lambda wanted: {"model": "Office", "os_version": "15.10", "filevault": True},
    )
    result = agent.run(config, "refresh", -1, directory)
    assert result["ok"] and result["values"]["compliant"]
    assert "private" not in json.dumps(result).lower()
    assert "filevault" not in result["values"]
    report = directory / "inventory.json"
    assert json.loads(report.read_text())["software"][0]["name"] == "Private App"
    for path in [directory, report, directory / "audit.jsonl"]:
        assert path.stat().st_mode & 0o077 == 0
    assert "Private App" not in (directory / "audit.jsonl").read_text()


def test_fixed_actions(tmp_path, monkeypatch, config):
    calls = []
    monkeypatch.setattr(os, "geteuid", lambda: 501)
    monkeypatch.setattr(probes, "command", lambda *args, **kw: calls.append(args))
    for op, value in [
        ("shutdown", -1),
        ("shell", -1),
        ("volume", 101),
        ("volume", "3; open file"),
    ]:
        assert not agent.run(config, op, value, tmp_path / "state")["ok"]
    assert not calls
    assert agent.run(config, "volume", 50, tmp_path / "state")["ok"]
    assert calls == [("/usr/bin/osascript", "-e", "set volume output volume 50")]
    config["actions"]["shortcut_0"] = {"shortcut": "A & B"}
    agent.run(config, "shortcut_0", -1, tmp_path / "state")
    assert calls[-1] == ("/usr/bin/shortcuts", "run", "A & B")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert not agent.run(config, "volume", 20, tmp_path / "state")["ok"]
    assert len(calls) == 2


def test_package_requires_pin_and_assessment(tmp_path, monkeypatch):
    calls = []
    package = tmp_path / "Update.pkg"
    package.write_bytes(b"test")
    spec = {"path": str(package), "sha256": "0" * 64}
    monkeypatch.setattr(probes, "command", lambda *args, **kw: calls.append(args))
    with pytest.raises(ValueError):
        agent.offer_package(spec, tmp_path / "state")
    assert not calls
    spec["sha256"] = hashlib.sha256(b"test").hexdigest()
    agent.offer_package(spec, tmp_path / "state")
    assert calls[-2][0] == "/usr/sbin/spctl"
    assert calls[-1][:3] == ("/usr/bin/open", "-b", "com.apple.installer")
    assert calls[-1][-1].endswith(spec["sha256"] + ".pkg")


@pytest.mark.parametrize(
    "bad",
    [
        {"helper_path": "relative"},
        {"update_interval": "2s"},
        {"policy": {"minimum_os": "bad"}},
        {"controls": {"command": {"name": "Command"}}},
        {
            "applications": [
                {
                    "path": "/tmp/Foo.app",
                    "requirement": "forbidden",
                    "minimum_version": "1.0",
                }
            ]
        },
        {"shortcuts": [{"shortcut": "-h", "button": {"name": "X"}}]},
    ],
)
def test_bad_options(bad):
    with pytest.raises(cv.Invalid):
        macos_agent.CONFIG_SCHEMA({"live": {"cpu_usage": {"name": "CPU"}}, **bad})


def test_remediation_is_scoped_and_rate_limited(monkeypatch, tmp_path):
    rules = {"remediation_shortcut": "Review Policy", "cooldown_hours": 24}
    directory = tmp_path / "policy"
    calls = []
    monkeypatch.setattr(os, "geteuid", lambda: 501)
    monkeypatch.setattr(probes, "command", lambda *args, **kw: calls.append(args))
    for checks, scheduled in [
        ({}, True),
        ({"sip": True}, True),
        ({"sip": False}, False),
        ({"sip": False, "firewall": None}, True),
    ]:
        agent.remediate(rules, directory, checks, scheduled)
    assert not calls
    assert "ran" in agent.remediate(rules, directory, {"sip": False}, True)
    assert agent.remediate(rules, directory, {"sip": False}, True) == "Cooldown"
    assert calls == [("/usr/bin/shortcuts", "run", "Review Policy")]


def test_package_rejects_bad_signature(monkeypatch, tmp_path):
    package = tmp_path / "Example.pkg"
    package.write_bytes(b"test")
    spec = {"path": str(package), "sha256": hashlib.sha256(b"test").hexdigest()}

    def reject(tool, *args, **kwargs):
        assert tool == "/usr/sbin/pkgutil"
        raise subprocess.CalledProcessError(1, tool)

    monkeypatch.setattr(probes, "command", reject)
    with pytest.raises(subprocess.CalledProcessError):
        agent.offer_package(spec, tmp_path / "state")
    assert not list((tmp_path / "state").iterdir())


def test_api_encryption_required(monkeypatch):
    for api in [{}, {"encryption": {}}]:
        monkeypatch.setattr(
            macos_agent.fv,
            "full_config",
            type("Config", (), {"get": staticmethod(lambda api=api: {"api": api})}),
        )
        with pytest.raises(cv.Invalid, match=r"api.encryption.key"):
            macos_agent.FINAL_VALIDATE_SCHEMA({})


def test_malformed_xml_does_not_break_inventory(tmp_path):
    app = tmp_path / "Broken.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(
        b'<?xml version="1.0"?><plist><dict>\x00'
    )
    assert policy.application(app) == (None, None, None)
