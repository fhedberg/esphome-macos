"""Validate host Bluetooth configuration and complete external-component codegen."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

import pytest
import yaml

import esphome
from esphome.__main__ import generate_cpp_contents
from esphome.components import (
    ble_device_base,
    bluetooth_connection,
    bluetooth_proxy,
    host_ble,
)
from esphome.config import read_config
import esphome.config_validation as cv
from esphome.const import (
    CONF_ACTIVE,
    CONF_ID,
    KEY_CORE,
    KEY_TARGET_FRAMEWORK,
    KEY_TARGET_PLATFORM,
    PLATFORM_HOST,
    PlatformFramework,
)
from esphome.core import CORE

COMPONENTS = ("host_ble", "ble_device_base", "bluetooth_connection", "bluetooth_proxy")
COMPONENTS_DIR = Path(host_ble.__file__).parent.parent


@pytest.fixture
def host_platform() -> None:
    CORE.data[KEY_CORE] = {
        KEY_TARGET_PLATFORM: PLATFORM_HOST,
        KEY_TARGET_FRAMEWORK: "host",
    }
    CORE.loaded_integrations.add(host_ble.DOMAIN)


def _write_config(tmp_path: Path, proxy: dict | None = None) -> Path:
    config_path = tmp_path / "host-ble.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "esphome": {"name": "host-ble-test"},
                "host": {},
                "external_components": [
                    {
                        "source": {"type": "local", "path": str(COMPONENTS_DIR)},
                        "components": list(COMPONENTS),
                    }
                ],
                "logger": {},
                "api": {},
                "host_ble": {CONF_ID: "mac_ble"},
                "bluetooth_proxy": proxy or {},
            }
        ),
        encoding="utf-8",
    )
    return config_path


def _generate(config_path: Path) -> str:
    CORE.config_path = config_path
    CORE.config = read_config({})
    assert CORE.config is not None
    generate_cpp_contents(CORE.config)
    return CORE.cpp_global_section + CORE.cpp_main_section


def test_bridge_defaults_keep_the_virtualenv_and_component_location() -> None:
    config = host_ble.CONFIG_SCHEMA({})
    assert config[host_ble.CONF_PYTHON_EXECUTABLE] == str(
        Path(sys.executable).absolute()
    )
    assert config[host_ble.CONF_HELPER_PATH] == str(
        Path(host_ble.__file__).with_name("bridge.py").resolve()
    )
    assert config[host_ble.CONF_USE_BDADDR] is True


@pytest.mark.parametrize(
    "key", [host_ble.CONF_PYTHON_EXECUTABLE, host_ble.CONF_HELPER_PATH]
)
@pytest.mark.parametrize(
    ("value", "message"),
    [("/tmp/bridge\0.py", "NUL"), ("relative-path", "absolute path")],
)
def test_bridge_paths_reject_invalid_exec_arguments(
    key: str, value: str, message: str
) -> None:
    with pytest.raises(cv.Invalid, match=message):
        host_ble.CONFIG_SCHEMA({key: value})


def test_bridge_paths_accept_spaces(tmp_path: Path) -> None:
    path = str(tmp_path / "virtual environment" / "python")
    config = host_ble.CONFIG_SCHEMA(
        {host_ble.CONF_PYTHON_EXECUTABLE: path, host_ble.CONF_HELPER_PATH: path}
    )
    assert config[host_ble.CONF_PYTHON_EXECUTABLE] == path
    assert config[host_ble.CONF_HELPER_PATH] == path


@pytest.mark.parametrize("slots", range(1, 10))
def test_proxy_slots_bind_the_explicit_hub(host_platform: None, slots: int) -> None:
    config = bluetooth_proxy.CONFIG_SCHEMA(
        {"ble_hub_id": "mac_ble", "connection_slots": slots}
    )
    assert config[CONF_ACTIVE] is True
    connections = config[bluetooth_proxy.CONF_CONNECTIONS]
    assert len(connections) == slots
    assert all(
        connection[host_ble.CONF_HOST_BLE_ID].id == "mac_ble"
        for connection in connections
    )
    assert all(
        connection[bluetooth_connection.CONF_BACKEND_ID].type
        is bluetooth_connection.HostGattClient
        for connection in connections
    )


@pytest.mark.parametrize("slots", [0, 10])
def test_proxy_rejects_slots_outside_the_host_limit(
    host_platform: None, slots: int
) -> None:
    with pytest.raises(cv.Invalid):
        bluetooth_proxy.CONFIG_SCHEMA({"connection_slots": slots})


def test_proxy_rejects_controller_cache_setting(host_platform: None) -> None:
    with pytest.raises(cv.Invalid, match="is esp32-only"):
        bluetooth_proxy.CONFIG_SCHEMA({"cache_services": True})


@pytest.mark.parametrize(
    "config",
    [
        {"connections": []},
        {"connections": [{} for _ in range(10)]},
        {"active": False, "connections": [{}]},
        {"ble_hub_id": "mac_ble", "connections": [{"host_ble_id": "other"}]},
    ],
)
def test_reject_invalid_connection_lists(host_platform: None, config: dict) -> None:
    with pytest.raises(cv.Invalid):
        bluetooth_proxy.CONFIG_SCHEMA(config)


def test_named_slots_share_the_proxy_hub(tmp_path: Path) -> None:
    proxy = {
        "ble_hub_id": "mac_ble",
        "connections": [{"id": "first_slot"}, {"id": "second_slot"}],
    }
    generated = _generate(_write_config(tmp_path, proxy))
    assert generated.count("->set_parent(mac_ble)") == 2
    assert "first_slot->set_backend(" in generated
    assert "second_slot->set_backend(" in generated
    assert CORE.config[bluetooth_proxy.DOMAIN]["connection_slots"] == 2


def test_missing_host_hub_names_the_component(host_platform: None) -> None:
    CORE.loaded_integrations.discard(host_ble.DOMAIN)
    with pytest.raises(cv.Invalid, match="add one of: host_ble"):
        bluetooth_proxy.CONFIG_SCHEMA({})


@pytest.mark.parametrize(
    ("proxy", "slots"), [({}, 3), ({"connection_slots": 1}, 1), ({"active": False}, 0)]
)
def test_host_proxy_generates_matching_backend_slots(
    tmp_path: Path, proxy: dict, slots: int
) -> None:
    generated = _generate(_write_config(tmp_path, {"ble_hub_id": "mac_ble", **proxy}))
    defines = {define.name: str(define.value) for define in CORE.defines}
    assert "USE_HOST_BLE" in defines
    assert "USE_BLE_SCANNER_STATE_CALLBACK" in defines
    assert defines["BLUETOOTH_PROXY_MAX_CONNECTIONS"] == str(slots)
    assert ("USE_BLE_GATT_CLIENT" in defines) == bool(slots)
    assert ("USE_BLUETOOTH_PROXY_CONNECTIONS" in defines) == bool(slots)
    assert generated.count("->set_parent(mac_ble)") == slots
    assert generated.count("->set_backend(") == slots
    assert "->set_ble_hub(mac_ble)" in generated
    if slots:
        assert defines[ble_device_base.GATT_CLIENT_COUNT_DEFINE] == str(slots)
    else:
        assert "HostGattClient" not in generated


@pytest.mark.parametrize("framework", list(PlatformFramework))
def test_host_backend_source_only_builds_for_host(framework: PlatformFramework) -> None:
    platform, target_framework = framework.value
    CORE.data[KEY_CORE] = {
        KEY_TARGET_PLATFORM: platform,
        KEY_TARGET_FRAMEWORK: target_framework,
    }
    excluded = bluetooth_connection.FILTER_SOURCE_FILES()
    assert ("bluetooth_connection_host.cpp" not in excluded) == (
        framework is PlatformFramework.HOST_NATIVE
    )
    if framework is PlatformFramework.HOST_NATIVE:
        assert "bluetooth_connection_hub.cpp" not in excluded
        assert "bluetooth_connection_bluedroid.cpp" in excluded
        assert "bluetooth_connection_rp2.cpp" in excluded


def test_external_components_load_their_own_bridge_and_codegen(tmp_path: Path) -> None:
    components_dir = tmp_path / "custom components"
    for component in COMPONENTS:
        shutil.copytree(
            COMPONENTS_DIR / component,
            components_dir / component,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    config_path = _write_config(tmp_path)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["external_components"] = [
        {
            "source": {"type": "local", "path": str(components_dir)},
            "components": list(COMPONENTS),
        }
    ]
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    script = textwrap.dedent(
        """
        from importlib import import_module
        from pathlib import Path
        import sys

        from esphome.__main__ import generate_cpp_contents
        from esphome.config import read_config
        from esphome.core import CORE

        CORE.config_path = Path(sys.argv[1])
        CORE.config = read_config({})
        assert CORE.config is not None
        components_dir = Path(sys.argv[2]).resolve()
        for name in ("host_ble", "ble_device_base", "bluetooth_connection", "bluetooth_proxy"):
            module = import_module("esphome.components." + name)
            assert Path(module.__file__).resolve().parent == components_dir / name
        assert CORE.config["host_ble"]["helper_path"] == str(components_dir / "host_ble" / "bridge.py")
        generate_cpp_contents(CORE.config)
        assert CORE.cpp_main_section.count("->set_parent(mac_ble)") == 3
        assert CORE.cpp_main_section.count("->set_backend(") == 3
        assert "USE_HOST_BLE" in {define.name for define in CORE.defines}
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(config_path), str(components_dir)],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(esphome.__file__).resolve().parent.parent),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
