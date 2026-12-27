"""Exercise the standalone macOS helper without Bluetooth or macOS imports."""

import asyncio
from collections.abc import AsyncGenerator, Callable
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
import pytest_asyncio

from esphome.components.host_ble import bridge

ADDRESS = "AABBCCDDEEFF"
DEVICE_UUID = "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
SERVICE_UUID = "0000180f-0000-1000-8000-00805f9b34fb"
CHARACTERISTIC_UUID = "00002a19-0000-1000-8000-00805f9b34fb"


def advertisement(**overrides: Any) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "local_name": None,
            "service_uuids": [],
            "service_data": {},
            "manufacturer_data": {},
            "tx_power": None,
            "rssi": -60,
            **overrides,
        }
    )


def ad_fields(payload: bytes) -> list[tuple[int, bytes]]:
    fields = []
    offset = 0
    while offset < len(payload):
        length = payload[offset]
        assert length > 0
        assert offset + length < len(payload)
        fields.append((payload[offset + 1], payload[offset + 2 : offset + length + 1]))
        offset += length + 1
    assert offset == len(payload)
    return fields


class Services(list):
    def get_descriptor(self, handle: int) -> Any:
        for service in self:
            for characteristic in service.characteristics:
                for descriptor in characteristic.descriptors:
                    if descriptor.handle == handle:
                        return descriptor
        return None


class FakeClient:
    def __init__(
        self, device: Any, disconnected_callback: Callable[..., None], **kwargs: Any
    ) -> None:
        self.device = device
        self.disconnected_callback = disconnected_callback
        self.is_connected = False
        self.mtu_size = 185
        self.callbacks: dict[int, Callable[..., None]] = {}
        self.services = Services(
            [
                SimpleNamespace(
                    uuid=SERVICE_UUID,
                    handle=1,
                    characteristics=[
                        SimpleNamespace(
                            uuid=CHARACTERISTIC_UUID,
                            handle=3,
                            properties=["read", "notify", "write"],
                            descriptors=[
                                SimpleNamespace(
                                    uuid=bridge.CCCD_UUID,
                                    handle=4,
                                    characteristic_handle=3,
                                ),
                                SimpleNamespace(
                                    uuid="00002901-0000-1000-8000-00805f9b34fb",
                                    handle=5,
                                    characteristic_handle=3,
                                ),
                            ],
                        )
                    ],
                )
            ]
        )
        self.connect = AsyncMock(side_effect=self._connect)
        self.disconnect = AsyncMock(side_effect=self._disconnect)
        self.read_gatt_char = AsyncMock(return_value=bytearray(b"\x42"))
        self.read_gatt_descriptor = AsyncMock(return_value=bytearray(b"label"))
        self.write_gatt_char = AsyncMock()
        self.write_gatt_descriptor = AsyncMock()
        self.start_notify = AsyncMock(side_effect=self._start_notify)
        self.stop_notify = AsyncMock(side_effect=self._stop_notify)

    async def _connect(self) -> None:
        self.is_connected = True

    async def _disconnect(self) -> None:
        self.is_connected = False
        self.disconnected_callback(self)

    async def _start_notify(self, handle: int, callback: Callable[..., None]) -> None:
        self.callbacks[handle] = callback

    async def _stop_notify(self, handle: int) -> None:
        self.callbacks.pop(handle, None)


class Harness:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.clients: list[FakeClient] = []
        self.scanner = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        self.scanner_factory = Mock(return_value=self.scanner)
        self.client_factory = Mock(side_effect=self.make_client)
        self.bridge = bridge.BluetoothBridge(
            self.scanner_factory, self.client_factory, self.emit, use_bdaddr=True
        )
        self.bridge.advertisement_received(
            SimpleNamespace(address="AA:BB:CC:DD:EE:FF"), advertisement()
        )

    def emit(self, event: dict[str, Any], *, lossy: bool = False) -> None:
        self.events.append(event)
        self.incoming.put_nowait(event)

    def make_client(self, *args: Any, **kwargs: Any) -> FakeClient:
        client = FakeClient(*args, **kwargs)
        self.clients.append(client)
        return client

    async def event(self, event_type: str, generation: int = 1) -> dict[str, Any]:
        async with asyncio.timeout(1):
            while True:
                event = await self.incoming.get()
                if (
                    event["event"] == event_type
                    and event.get("generation", generation) == generation
                ):
                    return event

    async def command(self, operation: str, generation: int = 1, **fields: Any) -> None:
        await self.bridge.dispatch(
            {"op": operation, "slot": 0, "generation": generation, **fields}
        )

    async def connect(self, generation: int = 1) -> FakeClient:
        await self.command("connect", generation, address=ADDRESS)
        assert (await self.event("connection", generation))["connected"]
        return self.clients[-1]


@pytest_asyncio.fixture
async def harness() -> AsyncGenerator[Harness]:
    instance = Harness()
    yield instance
    await instance.bridge.close()


def test_real_and_synthetic_addresses_are_explicit() -> None:
    assert bridge.device_address("aa:bb:cc:dd:ee:ff", True) == ADDRESS
    synthetic = bridge.device_address(DEVICE_UUID, False)
    assert synthetic == bridge.device_address(str(UUID(DEVICE_UUID)), False)
    assert len(synthetic) == 12
    assert int(synthetic[:2], 16) & 3 == 2
    with pytest.raises(ValueError, match="MAC address"):
        bridge.device_address(DEVICE_UUID, True)
    with pytest.raises(ValueError):
        bridge.device_address("AA:BB:CC:DD:EE:FF", False)


def test_missing_private_address_api_fails_explicitly() -> None:
    with pytest.raises(RuntimeError, match="cannot retrieve Bluetooth MAC addresses"):
        bridge.check_address_support(SimpleNamespace())
    manager = SimpleNamespace(retrieveAddressForPeripheral_=Mock())
    scanner = SimpleNamespace(
        _backend=SimpleNamespace(_manager=SimpleNamespace(central_manager=manager))
    )
    bridge.check_address_support(scanner)
    manager.retrieveAddressForPeripheral_.assert_not_called()


@pytest.mark.parametrize(
    ("service", "expected_type", "identifier"),
    [
        (SERVICE_UUID, 0x16, bytes.fromhex("0f18")),
        ("12345678-0000-1000-8000-00805f9b34fb", 0x20, bytes.fromhex("78563412")),
        (DEVICE_UUID, 0x21, UUID(DEVICE_UUID).bytes[::-1]),
    ],
)
def test_advertisement_uuid_encodings(
    service: str, expected_type: int, identifier: bytes
) -> None:
    payload = bridge.advertisement_bytes(advertisement(service_data={service: b"data"}))
    assert ad_fields(payload) == [(expected_type, identifier + b"data")]


def test_advertisement_preserves_available_fields() -> None:
    payload = bridge.advertisement_bytes(
        advertisement(
            local_name="Sensor",
            service_uuids=[SERVICE_UUID],
            service_data={SERVICE_UUID: b"\x42"},
            manufacturer_data={0x004C: b"\x01\x02"},
            tx_power=-8,
        )
    )
    assert ad_fields(payload) == [
        (0xFF, b"\x4c\x00\x01\x02"),
        (0x16, b"\x0f\x18\x42"),
        (0x03, b"\x0f\x18"),
        (0x0A, b"\xf8"),
        (0x09, b"Sensor"),
    ]


def test_advertisement_capacity_keeps_whole_fields_and_shortens_name() -> None:
    omitted = Mock()
    payload = bridge.advertisement_bytes(
        advertisement(
            local_name="Name" * 30,
            manufacturer_data={1: b"M" * 40},
            service_data={SERVICE_UUID: b"S" * 30},
        ),
        omitted,
    )
    assert len(payload) == 62
    assert ad_fields(payload) == [
        (0xFF, b"\x01\x00" + b"M" * 40),
        (0x08, b"NameNameNameName"),
    ]
    assert omitted.call_count == 2


def test_shortened_name_stops_at_utf8_boundary() -> None:
    payload = bridge.advertisement_bytes(advertisement(local_name="x" * 59 + "é"))
    assert ad_fields(payload) == [(0x08, b"x" * 59)]


@pytest.mark.parametrize(
    ("uuid", "width", "ad_type"),
    [
        (SERVICE_UUID, 2, 0x02),
        ("12345678" + SERVICE_UUID[8:], 4, 0x04),
        (DEVICE_UUID, 16, 0x06),
    ],
)
def test_partial_service_lists_keep_whole_uuids(
    uuid: str, width: int, ad_type: int
) -> None:
    omitted = Mock()
    payload = bridge.advertisement_bytes(
        advertisement(service_uuids=[uuid] * 40), omitted
    )
    assert ad_fields(payload) == [(ad_type, bridge._uuid_bytes(uuid) * (60 // width))]
    omitted.assert_called_once_with()


def test_only_power_loss_is_a_routine_scanner_outage() -> None:
    from bleak.exc import (
        BleakBluetoothNotAvailableError,
        BleakBluetoothNotAvailableReason,
    )

    for reason in BleakBluetoothNotAvailableReason:
        error = BleakBluetoothNotAvailableError("Bluetooth unavailable", reason)
        assert bridge.is_powered_off(error) == (
            reason is BleakBluetoothNotAvailableReason.POWERED_OFF
        )
    assert not bridge.is_powered_off(RuntimeError("Bluetooth device is turned off"))


@pytest.mark.asyncio
async def test_scanner_detects_adapter_loss_without_advertisements(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "SCANNER_CHECK_INTERVAL", 0)
    manager = SimpleNamespace(
        wait_until_ready=AsyncMock(),
        central_manager=SimpleNamespace(isScanning=Mock(return_value=False)),
    )
    harness.scanner._backend = SimpleNamespace(_manager=manager, seen_devices={})
    await harness.bridge.start()
    with pytest.raises(RuntimeError, match="stopped scanning"):
        await asyncio.wait_for(harness.bridge.watch_scanner(), 1)
    manager.wait_until_ready.assert_awaited_once()


@pytest.mark.asyncio
async def test_scanner_start_stop_and_bounded_cache(harness: Harness) -> None:
    await harness.bridge.start()
    assert await harness.event("ready") == {"event": "ready", "version": 1}
    harness.scanner_factory.assert_called_once_with(
        detection_callback=harness.bridge.advertisement_received,
        scanning_mode="active",
        cb={"use_bdaddr": True},
    )
    seen = {}
    harness.scanner._backend = SimpleNamespace(seen_devices=seen)
    for identifier in range(bridge.MAX_DEVICES + 1):
        seen[identifier] = object()
        harness.bridge.advertisement_received(
            SimpleNamespace(
                address=f"00:00:00:00:{identifier // 256:02X}:{identifier % 256:02X}"
            ),
            advertisement(),
        )
    assert len(harness.bridge.devices) == bridge.MAX_DEVICES
    assert len(seen) <= bridge.MAX_DEVICES
    assert "000000000000" not in harness.bridge.devices
    await harness.bridge.dispatch({"op": "stop_scan"})
    harness.scanner.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_services_and_gatt_operations(harness: Harness) -> None:
    client = await harness.connect()
    assert client.device is harness.bridge.devices[ADDRESS]
    await harness.command("services")
    response = await harness.event("services")
    characteristic = response["services"][0]["characteristics"][0]
    assert characteristic["properties"] == 0x1A
    assert characteristic["descriptors"][0] == {"uuid": bridge.CCCD_UUID, "handle": 4}
    for operation, handle, expected in (
        ("read_characteristic", 3, "42"),
        ("read_descriptor", 5, b"label".hex()),
    ):
        await harness.command(operation, handle=handle)
        response = await harness.event("read")
        assert (response["handle"], response["data"], response["error"]) == (
            handle,
            expected,
            0,
        )
    await harness.command("write_characteristic", handle=3, data="0102", response=True)
    assert (await harness.event("write"))["error"] == 0
    client.write_gatt_char.assert_awaited_once_with(3, b"\x01\x02", response=True)
    await harness.command("write_descriptor", handle=5, data="0304")
    assert (await harness.event("write"))["error"] == 0
    client.write_gatt_descriptor.assert_awaited_once_with(5, b"\x03\x04")
    await harness.command("pair")
    assert (await harness.event("pairing"))["error"] == bridge.ERROR_UNSUPPORTED


@pytest.mark.asyncio
@pytest.mark.parametrize("descriptor_first", [False, True])
async def test_cccd_and_notify_are_idempotent(
    harness: Harness, descriptor_first: bool
) -> None:
    client = await harness.connect()
    commands = [
        ("notify", {"handle": 3, "enable": True}, "notify"),
        ("write_descriptor", {"handle": 4, "data": "0100"}, "write"),
    ]
    if descriptor_first:
        commands.reverse()
    for operation, fields, event in commands:
        await harness.command(operation, **fields)
        assert (await harness.event(event))["error"] == 0
    client.start_notify.assert_awaited_once()
    client.write_gatt_descriptor.assert_not_awaited()
    client.callbacks[3](None, bytearray(b"update"))
    assert (await harness.event("notification"))["data"] == b"update".hex()
    await harness.command("write_descriptor", handle=4, data="0000")
    assert (await harness.event("write"))["error"] == 0
    await harness.command("notify", handle=3, enable=False)
    assert not (await harness.event("notify"))["enabled"]
    client.stop_notify.assert_awaited_once_with(3)


@pytest.mark.asyncio
async def test_read_temporarily_pauses_notifications(harness: Harness) -> None:
    client = await harness.connect()
    await harness.command("notify", handle=3, enable=True)
    await harness.event("notify")
    previous_callback = client.callbacks[3]

    async def read(handle: int) -> bytes:
        assert handle not in client.callbacks
        return b"read response"

    client.read_gatt_char.side_effect = read
    await harness.command("read_characteristic", handle=3)
    assert (await harness.event("read"))["data"] == b"read response".hex()
    assert 3 in client.callbacks
    assert client.start_notify.await_count == 2
    previous_callback(None, b"stale")
    assert not any(event["event"] == "notification" for event in harness.events)
    client.callbacks[3](None, b"current")
    assert (await harness.event("notification"))["data"] == b"current".hex()


@pytest.mark.asyncio
async def test_failed_notification_restore_reports_lost_subscription(
    harness: Harness,
) -> None:
    client = await harness.connect()
    await harness.command("notify", handle=3, enable=True)
    await harness.event("notify")
    client.start_notify.side_effect = RuntimeError("Cannot restore subscription")
    await harness.command("read_characteristic", handle=3)
    assert (await harness.event("read"))["error"] == bridge.ERROR_GENERAL
    assert not (await harness.event("connection"))["connected"]
    client.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_notification_arriving_during_subscription_is_forwarded(
    harness: Harness,
) -> None:
    client = await harness.connect()

    async def immediate_notify(handle: int, callback: Callable[..., None]) -> None:
        callback(None, bytearray(b"initial"))

    client.start_notify.side_effect = immediate_notify
    await harness.command("notify", handle=3, enable=True)
    assert (await harness.event("notification"))["data"] == b"initial".hex()
    assert (await harness.event("notify"))["error"] == 0


@pytest.mark.asyncio
async def test_stale_commands_and_callbacks_leave_new_session_connected(
    harness: Harness,
) -> None:
    old_client = await harness.connect()
    await harness.command("notify", handle=3, enable=True)
    await harness.event("notify")
    old_notification = old_client.callbacks[3]
    current_client = await harness.connect(2)
    await harness.command("disconnect", generation=1)
    assert (await harness.event("connection", 1))["error"] == bridge.ERROR_DISCONNECTED
    count = len(harness.events)
    old_client.disconnected_callback(old_client)
    old_notification(None, bytearray(b"stale"))
    assert len(harness.events) == count
    assert current_client.is_connected
    current_client.disconnect.assert_not_awaited()
    await harness.command("read_characteristic", generation=2, handle=3)
    assert (await harness.event("read", 2))["error"] == 0


@pytest.mark.asyncio
async def test_disconnect_cancels_pending_connection(harness: Harness) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def connecting() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    def factory(*args: Any, **kwargs: Any) -> FakeClient:
        client = harness.make_client(*args, **kwargs)
        client.connect.side_effect = connecting
        return client

    harness.client_factory.side_effect = factory
    await harness.command("connect", address=ADDRESS)
    await asyncio.wait_for(started.wait(), 1)
    await harness.command("disconnect")
    assert not (await harness.event("connection"))["connected"]
    assert cancelled.is_set()
    harness.clients[0].disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_pending_corebluetooth_connection_is_cancelled_at_the_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        sys.modules, "CoreBluetooth", SimpleNamespace(CBPeripheralStateConnecting=1)
    )
    peripheral = SimpleNamespace(state=Mock(return_value=1))
    manager = SimpleNamespace(disconnect=AsyncMock())
    client = SimpleNamespace(
        _backend=SimpleNamespace(
            _peripheral=peripheral, _central_manager_delegate=manager
        ),
        disconnect=AsyncMock(),
    )
    await bridge.disconnect_client(client)
    manager.disconnect.assert_awaited_once_with(peripheral)
    client.disconnect.assert_not_awaited()
    peripheral.state.return_value = 2
    await bridge.disconnect_client(client)
    client.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_link_loss_before_callback_releases_the_slot(harness: Harness) -> None:
    client = await harness.connect()
    client.is_connected = False
    await harness.command("read_characteristic", handle=3)
    assert (await harness.event("read"))["error"] == bridge.ERROR_DISCONNECTED
    assert not (await harness.event("connection"))["connected"]
    assert (await harness.connect(2)).is_connected


@pytest.mark.asyncio
async def test_repeated_replacement_waits_for_cancelled_session_cleanup(
    harness: Harness,
) -> None:
    old_client = await harness.connect()
    disconnect_started = asyncio.Event()
    allow_disconnect = asyncio.Event()

    async def disconnecting() -> None:
        disconnect_started.set()
        await allow_disconnect.wait()
        await old_client._disconnect()

    old_client.disconnect.side_effect = disconnecting
    await harness.command("connect", generation=2, address=ADDRESS)
    await asyncio.wait_for(disconnect_started.wait(), 1)
    await harness.command("connect", generation=3, address=ADDRESS)
    await asyncio.sleep(0)
    assert len(harness.clients) == 1
    allow_disconnect.set()
    assert (await harness.event("connection", 3))["connected"]
    assert len(harness.clients) == 2
    old_client.disconnect.assert_awaited_once()
    assert not any(
        event.get("generation") == 2 and event.get("connected")
        for event in harness.events
    )


@pytest.mark.asyncio
async def test_unknown_device_never_connects_by_address(harness: Harness) -> None:
    await harness.command("connect", address="112233445566")
    assert (await harness.event("connection"))["error"] == bridge.ERROR_DISCONNECTED
    harness.client_factory.assert_not_called()


@pytest.mark.asyncio
async def test_operation_failure_does_not_break_next_operation(
    harness: Harness,
) -> None:
    client = await harness.connect()
    error = RuntimeError("Insufficient authentication")
    error.att_error_code = 0x05
    client.read_gatt_char.side_effect = error
    await harness.command("read_characteristic", handle=3)
    assert (await harness.event("read"))["error"] == 0x05
    client.disconnect.assert_not_awaited()
    client.read_gatt_char.side_effect = None
    await harness.command("read_characteristic", handle=3)
    assert (await harness.event("read"))["error"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("backend_timeout", [False, True])
@pytest.mark.parametrize("notifying", [False, True])
async def test_operation_timeout_disconnects(
    harness: Harness, backend_timeout: bool, notifying: bool
) -> None:
    client = await harness.connect()
    harness.bridge.operation_timeout = 0.01
    if notifying:
        await harness.command("notify", handle=3, enable=True)
        assert (await harness.event("notify"))["error"] == 0

    async def blocked_read(_handle: int) -> bytes:
        await asyncio.Event().wait()
        return b""

    client.read_gatt_char.side_effect = (
        TimeoutError if backend_timeout else blocked_read
    )
    await harness.command("read_characteristic", handle=3)
    assert (await harness.event("read"))["error"] == bridge.ERROR_GENERAL
    response = await harness.event("connection")
    assert not response["connected"]
    assert response["error"] == bridge.ERROR_GENERAL
    client.disconnect.assert_awaited_once()
    assert not client.is_connected
    if notifying:
        client.start_notify.assert_awaited_once()
    await harness.command("read_characteristic", handle=3)
    assert (await harness.event("read"))["error"] == bridge.ERROR_DISCONNECTED
    client.read_gatt_char.assert_awaited_once()
    replacement = await harness.connect(2)
    await harness.command("read_characteristic", generation=2, handle=3)
    assert (await harness.event("read", 2))["error"] == 0
    assert replacement.is_connected


@pytest.mark.asyncio
async def test_unexpected_disconnect_is_reported(harness: Harness) -> None:
    client = await harness.connect()
    client.disconnected_callback(client)
    assert not (await harness.event("connection"))["connected"]


@pytest.mark.asyncio
async def test_gatt_requests_are_serialized(harness: Harness) -> None:
    client = await harness.connect()
    write_started = asyncio.Event()
    allow_write = asyncio.Event()

    async def blocked_write(*args: Any, **kwargs: Any) -> None:
        write_started.set()
        await allow_write.wait()

    client.write_gatt_char.side_effect = blocked_write
    await harness.command("write_characteristic", handle=3, data="01", response=True)
    await harness.command("read_characteristic", handle=3)
    await asyncio.wait_for(write_started.wait(), 1)
    client.read_gatt_char.assert_not_awaited()
    allow_write.set()
    assert (await harness.event("write"))["error"] == 0
    assert (await harness.event("read"))["error"] == 0


@pytest.mark.asyncio
async def test_lossy_scans_reserve_space_for_connection_events() -> None:
    output = bridge.EventOutput(limit=66)
    for _index in range(100):
        output.emit({"event": "advertisement"}, lossy=True)
    assert output.queue.qsize() == 2
    output.emit({"event": "connection", "connected": True})
    assert output.queue.qsize() == 3
    assert not output.failed.is_set()
    for _index in range(64):
        output.emit({"event": "notification"})
    assert output.failed.is_set()
    assert "overflow" in output.failure


@pytest.mark.parametrize("shutdown", [b"", b'{"op":"shutdown"}\n'])
def test_duplex_socket_commands_and_host_exit(shutdown: bytes) -> None:
    """Match the host's stdin/stdout descriptors and immediate exit on SIGTERM."""
    helper = (
        Path(__file__).resolve().parents[3] / "integration/fixtures/host_ble_helper.py"
    )
    components = Path(bridge.__file__).resolve().parents[1]
    parent, child = socket.socketpair()
    with (
        parent,
        child,
        subprocess.Popen(
            [sys.executable, "-u", str(helper), "--use-bdaddr"],
            env={**os.environ, "ESPHOME_MACOS_COMPONENTS": str(components)},
            stdin=child,
            stdout=child,
            stderr=subprocess.PIPE,
        ) as process,
    ):
        child.close()
        parent.settimeout(5)
        try:
            with parent.makefile("rb") as events:

                def receive(kind: str) -> dict:
                    while line := events.readline():
                        event = json.loads(line)
                        if event["event"] == kind:
                            return event
                    pytest.fail(f"Socket closed while waiting for {kind}")

                receive("ready")
                assert receive("scan")["running"] is True
                parent.sendall(b'{"op":"stop_scan"}\n{"op":"start_scan"}\n')
                assert receive("scan")["running"] is False
                assert receive("scan")["running"] is True
                receive("advertisement")
            parent.sendall(shutdown)
            parent.close()
            _, stderr = process.communicate(timeout=5)
            assert process.returncode == 0, stderr.decode()
        finally:
            if process.poll() is None:
                process.kill()


@pytest.mark.skipif(sys.platform == "darwin", reason="Exercises unsupported runtime")
def test_standalone_helper_rejects_non_macos() -> None:
    result = subprocess.run(
        [sys.executable, str(Path(bridge.__file__)), "--use-bdaddr"],
        input="",
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 1
    response = json.loads(result.stdout)
    assert response["event"] == "error"
    assert "requires macOS" in response["message"]
