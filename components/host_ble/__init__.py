"""macOS Bluetooth LE scanner and GATT bridge for the host platform."""

from pathlib import Path
import sys

import esphome.codegen as cg
from esphome.components import ble_device_base
import esphome.config_validation as cv
from esphome.types import ConfigType

AUTO_LOAD = ["ble_device_base", "json"]
DEPENDENCIES = ["host"]
DOMAIN = "host_ble"

CONF_HOST_BLE_ID = "host_ble_id"
CONF_PYTHON_EXECUTABLE = "python_executable"
CONF_HELPER_PATH = "helper_path"
CONF_USE_BDADDR = "use_bdaddr"
# Match the proxy's ESP32 configuration range. Keep the default at three.
MAX_CONNECTIONS = 9

host_ble_ns = cg.esphome_ns.namespace("host_ble")
HostBLE = host_ble_ns.class_("HostBLE", ble_device_base.BLEHub, cg.Component)

ble_device_base.register_hub_provider(DOMAIN)


def _absolute_path(value: str) -> str:
    if "\0" in value:
        raise cv.Invalid("Paths must not contain NUL characters")
    if not Path(value).is_absolute():
        raise cv.Invalid("An absolute path is required")
    return value


CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(HostBLE),
        cv.Optional(
            CONF_PYTHON_EXECUTABLE, default=str(Path(sys.executable).absolute())
        ): cv.All(cv.string_strict, _absolute_path),
        cv.Optional(
            CONF_HELPER_PATH,
            default=str(Path(__file__).with_name("bridge.py").resolve()),
        ): cv.All(cv.string_strict, _absolute_path),
        cv.Optional(CONF_USE_BDADDR, default=True): cv.boolean,
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config: ConfigType) -> None:
    cg.add_define("USE_HOST_BLE")
    var = await cg.new_component(config)
    cg.add(var.set_python_executable(config[CONF_PYTHON_EXECUTABLE]))
    cg.add(var.set_helper_path(config[CONF_HELPER_PATH]))
    cg.add(var.set_use_bdaddr(config[CONF_USE_BDADDR]))
