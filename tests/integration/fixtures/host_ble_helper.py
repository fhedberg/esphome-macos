"""Run the production JSON bridge against a deterministic, simulated Bleak radio."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.descriptor import BleakGATTDescriptor
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.backends.service import BleakGATTService, BleakGATTServiceCollection
from bleak.exc import (
    BleakBluetoothNotAvailableError,
    BleakBluetoothNotAvailableReason,
    BleakGATTProtocolError,
)
from bleak.uuids import normalize_uuid_16

sys.path.insert(0, str(Path(os.environ["ESPHOME_MACOS_COMPONENTS"]) / "host_ble"))
from bridge import BluetoothBridge, run  # noqa: E402

ADDRESS = "AA:BB:CC:DD:EE:FF"
PENDING = "AA:BB:CC:DD:11:22"
POWERED_OFF = asyncio.Event()


class Scanner:
    def __init__(self, detection_callback: Callable, **kwargs: Any) -> None:
        self.on_device = detection_callback
        self._backend = SimpleNamespace(_manager=self, seen_devices={})
        self.central_manager = SimpleNamespace(isScanning=lambda: True)

    async def wait_until_ready(self) -> None:
        if POWERED_OFF.is_set():
            raise BleakBluetoothNotAvailableError(
                "Bluetooth device is turned off",
                BleakBluetoothNotAvailableReason.POWERED_OFF,
            )

    def advertise(self, address: str = ADDRESS) -> None:
        self.on_device(
            BLEDevice(address, "MacBridge", None),
            AdvertisementData(
                local_name="MacBridge",
                manufacturer_data={0x004C: b"\x01\x02"},
                service_data={normalize_uuid_16(0x180F): b"\x2a"},
                service_uuids=[normalize_uuid_16(0x180F)],
                tx_power=-8,
                rssi=-42,
                platform_data=(),
            ),
        )

    def tick(self) -> None:
        self.advertise()
        self.timer = asyncio.get_running_loop().call_later(0.1, self.tick)

    async def start(self) -> None:
        for index in range(9):
            self.advertise(f"AA:BB:CC:DD:EE:{index:02X}")
        self.advertise(PENDING)
        self.tick()

    async def stop(self) -> None:
        self.timer.cancel()


class Client:
    mtu_size = 185
    is_connected = False

    def __init__(
        self, device: BLEDevice, disconnected_callback: Callable, **kwargs: Any
    ) -> None:
        self.device = device
        self.on_disconnect = disconnected_callback
        self.values = {2: b"\x2a", 3: b"\x00\x00", 4: b"Battery"}
        self.services = BleakGATTServiceCollection()
        service = BleakGATTService(None, 1, normalize_uuid_16(0x180F))
        self.services.add_service(service)
        characteristic = BleakGATTCharacteristic(
            None,
            2,
            normalize_uuid_16(0x2A19),
            ["read", "write-without-response", "write", "notify", "indicate"],
            lambda: 182,
            service,
        )
        self.services.add_characteristic(characteristic)
        for handle, uuid in ((3, 0x2902), (4, 0x2901)):
            self.services.add_descriptor(
                BleakGATTDescriptor(
                    None, handle, normalize_uuid_16(uuid), characteristic
                )
            )

    async def connect(self) -> None:
        if self.device.address == PENDING:
            await asyncio.Event().wait()
        self.is_connected = True

    async def disconnect(self) -> None:
        self.is_connected = False
        self.on_disconnect(self)

    async def read_gatt_char(self, handle: int) -> bytes:
        if handle == 65531:
            POWERED_OFF.set()  # The scanner watchdog detects this during a read.
            await asyncio.Event().wait()
        if handle == 65534:
            os._exit(1)  # Simulate a helper crash with a pending read.
        if handle == 65532:
            await asyncio.Event().wait()
        if handle == 65533:
            return bytes(513)  # Oversized reply must fail on the host.
        if handle not in self.values:
            raise BleakGATTProtocolError(0x0A)
        return self.values[handle]

    async def write_gatt_char(
        self, handle: int, data: bytes, *, response: bool
    ) -> None:
        self.values[handle] = data

    async def read_gatt_descriptor(self, handle: int) -> bytes:
        return self.values[handle]

    async def write_gatt_descriptor(self, handle: int, data: bytes) -> None:
        assert handle != 3  # CCCD writes must go through start/stop_notify.
        self.values[handle] = data

    async def start_notify(self, handle: int, callback: Callable) -> None:
        self.values[3] = b"\x01\x00"
        asyncio.get_running_loop().call_soon(callback, None, bytearray(b"\x12\x34"))

    async def stop_notify(self, handle: int) -> None:
        self.values[3] = b"\x00\x00"


def simulated_bridge(emit: Callable, *, use_bdaddr: bool) -> BluetoothBridge:
    def send(event: dict, **kwargs: Any) -> None:
        # Deliberately replay an old disconnect when the slot is reused.
        if event.get("connected") and event["generation"] > 1:
            emit({**event, "generation": event["generation"] - 1, "connected": False})
        emit(event, **kwargs)

    return BluetoothBridge(Scanner, Client, send, use_bdaddr=use_bdaddr)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run("--use-bdaddr" in sys.argv, simulated_bridge)))
