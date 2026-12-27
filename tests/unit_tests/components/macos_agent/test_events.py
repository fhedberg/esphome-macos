"""Event routing, partial updates and native notification delivery."""

import ctypes
import json
import select
import subprocess
import sys
from pathlib import Path

import pytest
from esphome.components.macos_agent import events


def test_partial_changes():
    readings = {"external_power": True, "charging": False, "muted": False}
    reports = []
    calls = []

    def sample(fields):
        calls.append(fields)
        return readings

    changes = events.Changes(readings, sample, reports.append)
    changes.refresh(events.EVENT_FIELDS, initial=True)
    assert reports == [readings]
    changes.refresh(events.CAMERA)
    assert len(calls) == 1
    changes.refresh(events.POWER)
    assert calls[-1] == {"external_power", "charging"}
    assert len(reports) == 1
    readings.update(charging=True, muted=True)
    changes.refresh(events.POWER)
    assert reports[-1] == {"charging": True}
    changes.refresh(events.OUTPUT)
    assert reports[-1] == {"muted": True}
    del readings["charging"]
    changes.refresh(events.POWER)
    assert reports[-1] == {"charging": None}
    changes.refresh(events.POWER)
    assert len(reports) == 4


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires Darwin notify")
def test_power_notifications():
    """Exercise the real run loop on a private channel, without changing Mac state."""
    script = """
import os
import sys
sys.path.insert(0, sys.argv[1])
import events
import probes
events.POWER_NOTIFICATIONS = ("io.esphome.macos.test." + str(os.getpid()),)
states = iter([(False, False), (True, False), (True, True)])
def sample(fields):
    power, charging = next(states)
    return {"external_power": power, "charging": charging}
probes.live = sample
events.watch({"watch": ["external_power", "charging"], "update_ms": 3600000}, probes)
"""
    with subprocess.Popen(
        [sys.executable, "-I", "-c", script, str(Path(events.__file__).parent)],
        stdout=subprocess.PIPE,
    ) as watcher:

        def receive():
            assert select.select([watcher.stdout], [], [], 5)[0]
            line = watcher.stdout.readline()
            assert line
            return json.loads(line)["values"]

        try:
            channel = f"io.esphome.macos.test.{watcher.pid}".encode()
            notify = ctypes.CDLL(None).notify_post
            assert receive() == {"external_power": False, "charging": False}
            assert notify(channel) == 0
            assert receive() == {"external_power": True}
            assert notify(channel) == 0
            assert receive() == {"charging": True}
        finally:
            watcher.terminate()
