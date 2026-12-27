"""Scripted Mac for the native encrypted host integration test."""

import json
import sys
import time
from pathlib import Path

helper = Path(__file__)


def wait_for(suffix):
    signal = helper.with_suffix(suffix)
    deadline = time.monotonic() + 20
    while not signal.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Missing test signal: {suffix}")
        time.sleep(0.01)


settings = json.loads(sys.argv[1])
operation = sys.argv[2]
assert settings["policy"]["minimum_os"] == "15.0"
assert settings["node"] == "mac-agent-test"
assert settings["applications"][0]["minimum_version"] == "2.0"
assert "serial_number" not in settings["inventory"]
assert settings["actions"]["shortcut_0"] == {"shortcut": "Focus & lights"}
values = {}
message = "done"
assert settings["live"] == ["cpu_usage"]
assert set(settings["watch"]) == {
    "charging",
    "external_power",
    "volume_level",
    "battery_level",
    "screen_locked",
}
if operation in ("inventory", "refresh"):
    with helper.with_suffix(".inventory").open("a") as history:
        print(operation, file=history)

if operation == "watch":

    def emit(values):
        print(json.dumps({"operation": "watch", "values": values}), flush=True)

    if helper.with_suffix(".stop").exists():
        emit(
            {
                "external_power": False,
                "charging": False,
                "battery_level": 84,
                "screen_locked": False,
                "volume_level": 42,
            }
        )
        time.sleep(60)
        sys.exit(0)
    emit(
        {
            "external_power": False,
            "charging": False,
            "battery_level": 83,
            "screen_locked": False,
            "volume_level": 42,
        }
    )
    wait_for(".event")
    emit({"external_power": True})
    wait_for(".charge")
    emit({"charging": True})
    wait_for(".unavailable")
    emit({"charging": None})
    wait_for(".stop")
    sys.exit(0)
if operation == "inventory":
    values = {
        "compliant": True,
        "app_0_installed": True,
        "app_0_version": "2.3",
        "app_0_compliant": True,
        "model": "Test Mac",
    }
elif operation == "live":
    values = {"cpu_usage": 23}
elif operation == "mute":
    print("malformed")
    sys.exit(0)
elif operation == "refresh":
    helper.with_suffix(".event").touch()
    wait_for(".finish")
    values = {"compliant": None, "model": "Refreshed Mac"}
elif operation == "volume":
    message = "volume " + sys.argv[3]
elif operation == "shortcut_0":
    message = settings["actions"][operation]["shortcut"]
else:
    raise ValueError(operation)
print(
    json.dumps(
        {"operation": operation, "values": values, "ok": True, "message": message}
    )
)
