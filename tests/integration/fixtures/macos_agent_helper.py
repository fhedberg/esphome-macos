"""Scripted Mac for the native encrypted host integration test."""

import json
import sys
import time
from pathlib import Path

settings = json.loads(sys.argv[1])
operation = sys.argv[2]
assert settings["policy"]["minimum_os"] == "15.0"
assert settings["node"] == "mac-agent-test"
assert settings["applications"][0]["minimum_version"] == "2.0"
assert "serial_number" not in settings["inventory"]
assert settings["actions"]["shortcut_0"] == {"shortcut": "Focus & lights"}
values = {}
message = "done"
signal = Path(__file__).with_suffix(".event")
assert settings["live"] == ["cpu_usage"]
assert set(settings["watch"]) == {
    "charging",
    "external_power",
    "volume_level",
    "battery_level",
    "screen_locked",
}
if operation == "watch":

    def emit(values):
        print(json.dumps({"operation": "watch", "values": values}), flush=True)

    if signal.with_suffix(".stop").exists():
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
    while not signal.exists():
        time.sleep(0.01)
    emit({"external_power": True})
    time.sleep(0.5)
    emit({"charging": True})
    time.sleep(0.5)
    emit({"charging": None})
    while not signal.with_suffix(".stop").exists():
        time.sleep(0.02)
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
    signal.touch()
    time.sleep(2)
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
