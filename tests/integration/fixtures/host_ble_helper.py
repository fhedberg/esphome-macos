"""Deterministic JSON-lines Bluetooth helper for host API integration tests."""

from __future__ import annotations

import json
import os
import select
import sys
import time
from typing import Any

ADDRESS = "AABBCCDDEEFF"
ADVERTISEMENT = "0201060a094d6163427269646765"
SERVICES = [
    {
        "uuid": "0000180f-0000-1000-8000-00805f9b34fb",
        "handle": 1,
        "characteristics": [
            {
                "uuid": "00002a19-0000-1000-8000-00805f9b34fb",
                "handle": 2,
                "properties": 62,
                "descriptors": [
                    {"uuid": "00002902-0000-1000-8000-00805f9b34fb", "handle": 3},
                    {"uuid": "00002901-0000-1000-8000-00805f9b34fb", "handle": 4},
                ],
            }
        ],
    }
]


def emit(event: str, **fields: Any) -> None:
    sys.stdout.write(json.dumps({"event": event, **fields}) + "\n")
    sys.stdout.flush()


def main() -> None:
    """Serve fixture data and inject stale replies and a helper failure."""
    sessions: dict[int, dict[int, str]] = {}
    pending_connections: set[int] = set()
    emit("ready", version=1)
    emit("scan", running=True)
    pending = b""
    next_advertisement = 0.0
    while True:
        now = time.monotonic()
        if now >= next_advertisement:
            emit(
                "advertisement",
                address=ADDRESS,
                addr_type=0,
                rssi=-42,
                data=ADVERTISEMENT,
            )
            next_advertisement = now + 0.1
        readable, _, _ = select.select([sys.stdin.fileno()], [], [], 0.05)
        if not readable:
            continue
        chunk = os.read(sys.stdin.fileno(), 8192)
        if not chunk:
            return
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            command = json.loads(line)
            operation = command["op"]
            slot = command["slot"]
            generation = command["generation"]
            reply = {"slot": slot, "generation": generation}
            handle = command.get("handle", 0)
            if operation == "connect":
                if generation > 1:
                    emit(
                        "connection",
                        slot=slot,
                        generation=generation - 1,
                        connected=False,
                        mtu=0,
                        error=0,
                    )
                sessions[slot] = {2: "2a", 3: "0000", 4: "42617474657279"}
                if command["address"] == "AABBCCDD1122":
                    pending_connections.add(slot)
                    continue
                emit("connection", **reply, connected=True, mtu=185, error=0)
            elif operation == "disconnect":
                sessions.pop(slot, None)
                if slot in pending_connections:
                    pending_connections.remove(slot)
                    emit("connection", **reply, connected=True, mtu=185, error=0)
                emit("connection", **reply, connected=False, mtu=0, error=0)
            elif operation == "services":
                emit("services", **reply, services=SERVICES, error=0)
            elif handle == 65534:
                return
            elif operation in {"read_characteristic", "read_descriptor"}:
                if handle == 65532:
                    continue
                if handle == 65533:
                    emit("read", **reply, handle=handle, data="zz", error=0)
                elif handle not in sessions[slot]:
                    emit("read", **reply, handle=handle, data="", error=10)
                else:
                    emit(
                        "read",
                        **reply,
                        handle=handle,
                        data=sessions[slot][handle],
                        error=0,
                    )
            elif operation in {"write_characteristic", "write_descriptor"}:
                sessions[slot][handle] = command["data"]
                emit("write", **reply, handle=handle, error=0)
            elif operation == "notify":
                emit(
                    "notify",
                    **reply,
                    handle=handle,
                    enabled=command["enable"],
                    error=0,
                )
                if command["enable"]:
                    emit("notification", **reply, handle=handle, data="1234")
            else:
                raise AssertionError(f"Unexpected helper operation: {operation}")


if __name__ == "__main__":
    main()
