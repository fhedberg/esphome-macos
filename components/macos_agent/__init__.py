"""Generate an opt-in Mac inventory and management node."""

import json
import re
import sys
from pathlib import Path

import esphome.codegen as cg
import esphome.config_validation as cv
import esphome.final_validate as fv
from esphome.components import binary_sensor, button, number, sensor, text_sensor
from esphome.core import CORE
from packaging.version import InvalidVersion, Version
from voluptuous import Match

from .events import EVENT_FIELDS

DEPENDENCIES = ["host", "api"]
AUTO_LOAD = ["sensor", "binary_sensor", "text_sensor", "button", "number", "json"]

ns = cg.esphome_ns.namespace("macos_agent")
Agent = ns.class_("Agent", cg.Component)
Action = ns.class_("ActionButton", button.Button)
Volume = ns.class_("Volume", number.Number)

# Live entities with change notifications are routed to the event worker.
LIVE = {
    "cpu_usage": ("%", 1),
    "memory_usage": ("%", 1),
    "disk_free": ("GiB", 1),
    "disk_usage": ("%", 1),
    "uptime": ("s", 0),
    "load_average": ("", 2),
    "idle_time": ("s", 0),
    "battery_level": ("%", 0),
    "volume_level": ("%", 0),
    "charging": bool,
    "external_power": bool,
    "screen_locked": bool,
    "microphone_active": bool,
    "camera_active": bool,
    "muted": bool,
    "active_app": str,
    "console_user": str,
    "ip_address": str,
    "network_interface": str,
}
SECURITY = (
    "filevault",
    "firewall",
    "gatekeeper",
    "sip",
    "mdm_enrolled",
    "automatic_checks",
)
INVENTORY = {
    "computer_name": str,
    "model": str,
    "serial_number": str,
    "architecture": str,
    "processor": str,
    "os_version": str,
    "os_build": str,
    "memory_total": ("GiB", 1),
    "disk_total": ("GiB", 1),
    "cpu_cores": ("", 0),
    "battery_cycles": ("", 0),
    "battery_health": ("%", 0),
    "battery_condition": str,
    "apps_installed": ("", 0),
    "profiles_installed": ("", 0),
    "pending_updates": ("", 0),
    "last_update_scan": str,
    "last_backup": str,
    "automatic_enrollment": bool,
    **dict.fromkeys(SECURITY, bool),
    "compliant": bool,
    "policy_status": str,
    "remediation_status": str,
    "last_check_in": str,
}
STATUS = {"agent_healthy": bool, "last_action": str, "action_success": bool}
ACTIONS = (
    "refresh",
    "lock_screen",
    "sleep_display",
    "sleep_mac",
    "mute",
    "unmute",
    "open_updates",
    "start_backup",
    "restart",
    "shutdown",
)


def _entity(kind):
    if kind is str:
        return text_sensor.text_sensor_schema(text_sensor.TextSensor)
    if kind is bool:
        return binary_sensor.binary_sensor_schema(binary_sensor.BinarySensor)
    unit, decimals = kind
    return sensor.sensor_schema(
        sensor.Sensor,
        unit_of_measurement=unit,
        accuracy_decimals=decimals,
        state_class="measurement",
    )


def _group(fields):
    return cv.Schema({cv.Optional(key): _entity(kind) for key, kind in fields.items()})


def _path(value):
    value = cv.string_strict(value)
    if not Path(value).is_absolute() or "\0" in value or ".." in Path(value).parts:
        raise cv.Invalid("Expected an absolute path without NUL or parent traversal")
    return value


def _version(value):
    value = cv.string_strict(value)
    try:
        Version(value)
    except InvalidVersion as exc:
        raise cv.Invalid("Expected a version string such as '15.2'") from exc
    return value


def _shortcut(value):
    value = cv.string_strict(value)
    if (
        not re.fullmatch(r"[^\x00-\x1f\x7f-][^\x00-\x1f\x7f]{0,127}", value)
        or not value.strip()
    ):
        raise cv.Invalid(
            "Expected a Shortcut name without control characters or leading '-'"
        )
    return value


_BUTTON = button.button_schema(Action)
_PACKAGE = cv.Schema(
    {
        cv.Required("path"): cv.All(_path, Match(r"^/.+\.pkg$")),
        cv.Required("sha256"): cv.All(cv.string_strict, Match(r"^[A-Fa-f0-9]{64}$")),
        cv.Required("button"): _BUTTON,
    }
)
_APP = cv.Schema(
    {
        cv.Required("path"): cv.All(_path, Match(r"^/.+\.app$")),
        cv.Optional("requirement", default="required"): cv.one_of(
            "required", "optional", "forbidden"
        ),
        cv.Optional("minimum_version"): _version,
        cv.Optional("installed"): _entity(bool),
        cv.Optional("version"): _entity(str),
        cv.Optional("compliant"): _entity(bool),
        cv.Optional("installer"): _PACKAGE,
        cv.Optional("launch"): _BUTTON,
    }
)
_POLICY = cv.Schema(
    {
        **{cv.Optional("require_" + key): cv.boolean for key in SECURITY},
        cv.Optional("minimum_os"): _version,
        cv.Optional("minimum_free_gib"): cv.float_range(min=0, max=1_000_000),
        cv.Optional("required_profiles"): cv.ensure_list(
            cv.All(cv.string_strict, Match(r"^[a-zA-Z0-9._-]+$"))
        ),
        cv.Optional("notify_on_failure", default=False): cv.boolean,
        cv.Optional("remediation_shortcut"): _shortcut,
        cv.Optional("cooldown_hours", default=24): cv.int_range(min=1, max=720),
    }
)


def _validate(config):
    if (
        not any(
            config[key]
            for key in (
                "inventory",
                "live",
                "status",
                "controls",
                "applications",
                "shortcuts",
            )
        )
        and not config["save_inventory"]
    ):
        raise cv.Invalid("Configure at least one entity or enable save_inventory")
    seen = set()
    for app in config["applications"]:
        if app["path"].casefold() in seen:
            raise cv.Invalid("Application paths must be unique")
        seen.add(app["path"].casefold())
        if app["requirement"] == "forbidden" and (
            "installer" in app or "minimum_version" in app or "launch" in app
        ):
            raise cv.Invalid(
                "A forbidden application cannot have launch, installer or minimum version"
            )
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(Agent),
            cv.Optional(
                "python_executable", default=str(Path(sys.executable).absolute())
            ): _path,
            cv.Optional(
                "helper_path",
                default=str(Path(__file__).with_name("agent.py").resolve()),
            ): _path,
            cv.Optional("update_interval", default="30s"): cv.time_period_range(
                cv.positive_time_period_milliseconds, min="5s", max="1h"
            ),
            cv.Optional("inventory_interval", default="1h"): cv.time_period_range(
                cv.positive_time_period_milliseconds, min="1min", max="7d"
            ),
            cv.Optional("live", default={}): _group(LIVE),
            cv.Optional("inventory", default={}): _group(INVENTORY),
            cv.Optional("status", default={}): _group(STATUS),
            cv.Optional("controls", default={}): cv.Schema(
                {
                    **{cv.Optional(key): _BUTTON for key in ACTIONS},
                    cv.Optional("volume"): number.number_schema(
                        Volume, unit_of_measurement="%"
                    ),
                }
            ),
            cv.Optional("applications", default=[]): cv.All(
                cv.ensure_list(_APP), cv.Length(max=64)
            ),
            cv.Optional("shortcuts", default=[]): cv.All(
                cv.ensure_list(
                    cv.Schema(
                        {
                            cv.Required("shortcut"): _shortcut,
                            cv.Required("button"): _BUTTON,
                        }
                    )
                ),
                cv.Length(max=32),
            ),
            cv.Optional("policy", default={}): _POLICY,
            cv.Optional("save_inventory", default=False): cv.boolean,
            cv.Optional("audit", default=True): cv.boolean,
        }
    ).extend(cv.COMPONENT_SCHEMA),
    _validate,
)


def _require_encryption(config):
    api = fv.full_config.get()["api"]
    if not (api.get("encryption") or {}).get("key"):
        raise cv.Invalid("macos_agent requires a preconfigured api.encryption.key")
    return config


FINAL_VALIDATE_SCHEMA = _require_encryption


async def _bind(var, key, kind, conf, group):
    if kind is bool:
        entity = await binary_sensor.new_binary_sensor(conf)
    elif kind is str:
        entity = await text_sensor.new_text_sensor(conf)
    else:
        entity = await sensor.new_sensor(conf)
    cg.add(var.bind(key, entity, group))


async def to_code(config):
    var = await cg.new_component(config)
    settings = {key: config[key] for key in ("save_inventory", "audit", "policy")}
    settings.update(node=CORE.name, applications=[], actions={})
    for group, fields in (("live", LIVE), ("inventory", INVENTORY), ("status", STATUS)):
        settings[group] = list(config[group])
        for key, conf in config[group].items():
            source = "watch" if group == "live" and key in EVENT_FIELDS else group
            await _bind(var, key, fields[key], conf, source)

    for key, conf in config["controls"].items():
        if key == "volume":
            slider = await number.new_number(
                conf, var, min_value=0, max_value=100, step=1
            )
            cg.add(var.set_volume(slider))
            if "volume_level" not in settings["live"]:
                settings["live"].append("volume_level")
        else:
            await button.new_button(conf, var, key)
        settings["actions"][key] = {}

    for index, app in enumerate(config["applications"]):
        settings["applications"].append(
            {
                key: app[key]
                for key in ("path", "requirement", "minimum_version")
                if key in app
            }
        )
        for field in ("version", "installed", "compliant"):
            if field in app:
                await _bind(
                    var,
                    f"app_{index}_{field}",
                    str if field == "version" else bool,
                    app[field],
                    "inventory",
                )
        if "launch" in app:
            key = f"launch_{index}"
            settings["actions"][key] = {"path": app["path"]}
            await button.new_button(app["launch"], var, key)
        if "installer" in app:
            key = f"install_{index}"
            package = app["installer"]
            settings["actions"][key] = {
                "path": package["path"],
                "sha256": package["sha256"],
            }
            await button.new_button(package["button"], var, key)

    for index, item in enumerate(config["shortcuts"]):
        key = f"shortcut_{index}"
        settings["actions"][key] = {"shortcut": item["shortcut"]}
        await button.new_button(item["button"], var, key)

    settings["watch"] = [key for key in settings["live"] if key in EVENT_FIELDS]
    settings["live"] = [key for key in settings["live"] if key not in EVENT_FIELDS]
    settings["update_ms"] = config["update_interval"].total_milliseconds
    data = json.dumps(settings, separators=(",", ":"), allow_nan=False)
    if len(data) > 32768:
        raise cv.Invalid("Agent configuration exceeds 32 KiB")
    cg.add(
        var.configure(
            config["python_executable"],
            config["helper_path"],
            data,
            config["inventory_interval"],
            bool(settings["live"]),
            bool(settings["watch"]),
        )
    )
