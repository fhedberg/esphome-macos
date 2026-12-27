"""Standalone CoreBluetooth bridge using a versioned JSON-lines protocol.

Advertisement fields are reconstructed from CoreBluetooth's parsed data, not
original over-the-air packets. CoreBluetooth does not expose address types.
Reading a notifying characteristic temporarily pauses its notifications because
CoreBluetooth delivers read responses and notifications through the same callback.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
import logging
import os
import re
import socket
import stat
import sys
from typing import Any
from uuid import UUID

_LOGGER = logging.getLogger("host_ble")
PROTOCOL_VERSION = 1
MAX_DEVICES = 256
MAX_SLOTS = 9
MAX_PENDING_OPERATIONS = 32
MAX_ADVERTISEMENT_BYTES = 62
OPERATION_TIMEOUT = 25.0
CONNECT_TIMEOUT = 40.0
DISCONNECT_TIMEOUT = 5.0
SCANNER_START_TIMEOUT = 110.0
SCANNER_CHECK_INTERVAL = 5.0
ERROR_UNSUPPORTED = 0x06
ERROR_GENERAL = 0x0E
ERROR_DISCONNECTED = -1
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"
PROPERTY_BITS = {
    "broadcast": 0x01,
    "read": 0x02,
    "write-without-response": 0x04,
    "write": 0x08,
    "notify": 0x10,
    "indicate": 0x20,
    "authenticated-signed-writes": 0x40,
    "extended-properties": 0x80,
}
RESPONSE_EVENTS = {
    "connect": "connection",
    "disconnect": "connection",
    "services": "services",
    "read_characteristic": "read",
    "read_descriptor": "read",
    "write_characteristic": "write",
    "write_descriptor": "write",
    "notify": "notify",
    "pair": "pairing",
}


def device_address(address: str, use_bdaddr: bool) -> str:
    """Return a real address or an explicitly selected synthetic identity."""
    if use_bdaddr:
        if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", address):
            raise ValueError("CoreBluetooth did not supply a Bluetooth MAC address")
        return address.replace(":", "").upper()
    identity = bytearray(hashlib.sha256(UUID(address).bytes).digest()[:6])
    identity[0] = (identity[0] | 0x02) & 0xFE
    return identity.hex().upper()


def _uuid_bytes(value: str) -> bytes:
    normalized = str(UUID(value))
    if normalized.endswith("-0000-1000-8000-00805f9b34fb"):
        short = int(normalized[:8], 16)
        return short.to_bytes(2 if short <= 0xFFFF else 4, "little")
    return UUID(value).bytes[::-1]


def advertisement_bytes(
    advertisement: Any, omitted: Callable[[], None] | None = None
) -> bytes:
    """Rebuild supported AD elements without inventing unavailable fields."""
    result = bytearray()

    def append(ad_type: int, payload: bytes) -> None:
        if (
            len(payload) > 254
            or len(result) + len(payload) + 2 > MAX_ADVERTISEMENT_BYTES
        ):
            if omitted is not None:
                omitted()
            return
        result.extend((len(payload) + 1, ad_type))
        result.extend(payload)

    for manufacturer, data in advertisement.manufacturer_data.items():
        append(0xFF, manufacturer.to_bytes(2, "little") + bytes(data))
    for service, data in advertisement.service_data.items():
        identifier = _uuid_bytes(service)
        append({2: 0x16, 4: 0x20, 16: 0x21}[len(identifier)], identifier + bytes(data))
    identifiers = [_uuid_bytes(service) for service in advertisement.service_uuids]
    for width, ad_type in ((2, 0x03), (4, 0x05), (16, 0x07)):
        values = [value for value in identifiers if len(value) == width]
        capacity = max(0, MAX_ADVERTISEMENT_BYTES - len(result) - 2) // width
        if len(values) > capacity:
            # The preceding AD type denotes an incomplete list of this width.
            ad_type -= 1
            if omitted is not None:
                omitted()
        if values and capacity:
            append(ad_type, b"".join(values[:capacity]))
    if advertisement.tx_power is not None:
        append(0x0A, int(advertisement.tx_power).to_bytes(1, "little", signed=True))
    if advertisement.local_name:
        name = advertisement.local_name.encode("utf-8")
        available = max(0, MAX_ADVERTISEMENT_BYTES - len(result) - 2)
        if available < len(name) and omitted is not None:
            omitted()
        if len(name) <= available:
            append(0x09, name)
        elif shortened := name[:available].decode("utf-8", "ignore").encode("utf-8"):
            append(0x08, shortened)
    return bytes(result)


def error_code(error: Exception) -> int:
    if isinstance(error, NotImplementedError):
        return ERROR_UNSUPPORTED
    if isinstance(error, ConnectionError):
        return ERROR_DISCONNECTED
    # BleakGATTProtocolError.code is an IntEnum in Bleak 3.1.
    code = getattr(error, "code", getattr(error, "att_error_code", None))
    if isinstance(code, int) and 0 < code <= 0xFF:
        return int(code)
    return ERROR_GENERAL


def is_powered_off(error: Exception) -> bool:
    """Only treat the explicit CoreBluetooth power state as a routine outage."""
    try:
        from bleak.exc import (
            BleakBluetoothNotAvailableError,
            BleakBluetoothNotAvailableReason,
        )
    except ImportError:
        # Preserve the original startup error if Bleak is missing.
        return False
    return (
        isinstance(error, BleakBluetoothNotAvailableError)
        and error.reason is BleakBluetoothNotAvailableReason.POWERED_OFF
    )


def check_address_support(scanner: Any) -> None:
    """Fail clearly when the explicitly requested private address API is absent."""
    backend = getattr(scanner, "_backend", None)
    manager = getattr(getattr(backend, "_manager", None), "central_manager", None)
    if manager is None or not hasattr(manager, "retrieveAddressForPeripheral_"):
        raise RuntimeError(
            "This Bleak/macOS version cannot retrieve Bluetooth MAC addresses; "
            "synthetic identities require explicitly disabling use_bdaddr"
        )


async def disconnect_client(client: Any) -> None:
    """Release both established links and pending CoreBluetooth connects."""
    backend = getattr(client, "_backend", None)
    if (peripheral := getattr(backend, "_peripheral", None)) is not None:
        from CoreBluetooth import CBPeripheralStateConnecting

        # Bleak 3.1 disconnect() does nothing for a still-connecting peer.
        # Cancelling the asyncio task alone leaves the OS request outstanding.
        if peripheral.state() == CBPeripheralStateConnecting:
            await backend._central_manager_delegate.disconnect(peripheral)
            return
    await client.disconnect()


@dataclass
class Session:
    slot: int
    generation: int
    client: Any = None
    task: asyncio.Task[None] | None = None
    previous: Session | None = None
    cleanup_task: asyncio.Task[int] | None = None
    queue: asyncio.Queue[dict[str, Any]] = field(
        default_factory=lambda: asyncio.Queue(MAX_PENDING_OPERATIONS)
    )
    notifications: dict[int, Callable[..., None]] = field(default_factory=dict)
    closing: bool = False


class BluetoothBridge:
    def __init__(
        self,
        scanner_factory: Callable[..., Any],
        client_factory: Callable[..., Any],
        emit: Callable[..., None],
        *,
        use_bdaddr: bool,
        operation_timeout: float = OPERATION_TIMEOUT,
    ) -> None:
        self.client_factory = client_factory
        self.emit = emit
        self.use_bdaddr = use_bdaddr
        self.operation_timeout = operation_timeout
        self.devices: OrderedDict[str, Any] = OrderedDict()
        self.sessions: dict[int, Session] = {}
        self.cleanup_tasks: set[asyncio.Task[None]] = set()
        self.scanning = False
        self.omission_logged_at: float | None = None
        self.scanner = scanner_factory(
            detection_callback=self.advertisement_received,
            scanning_mode="active",
            cb={"use_bdaddr": use_bdaddr},
        )

    async def start(self) -> None:
        mode = (
            "undocumented real MAC lookup"
            if self.use_bdaddr
            else "synthetic UUID identities"
        )
        _LOGGER.info("Bluetooth identity mode: %s", mode)
        _LOGGER.info(
            "Advertisements are reconstructed; address types, passive scans, and explicit pairing are unavailable"
        )
        # A subscriber can issue a GATT request as soon as it sees RUNNING.
        # Enable command handling on the host before exposing that state.
        await self.set_scanning(True, report=False)
        self.emit({"event": "ready", "version": PROTOCOL_VERSION})
        self.emit({"event": "scan", "running": self.scanning})

    async def set_scanning(self, enabled: bool, *, report: bool = True) -> None:
        if enabled != self.scanning:
            # The first start can wait for the macOS permission dialog. Stay
            # within the host's two-minute startup deadline.
            timeout = SCANNER_START_TIMEOUT if enabled else self.operation_timeout
            async with asyncio.timeout(timeout):
                await (self.scanner.start() if enabled else self.scanner.stop())
            self.scanning = enabled
        if report:
            self.emit({"event": "scan", "running": enabled})

    async def watch_scanner(self) -> None:
        """Surface adapter loss even when no peripheral is advertising."""
        backend = getattr(self.scanner, "_backend", None)
        manager = getattr(backend, "_manager", None)
        while True:
            await asyncio.sleep(SCANNER_CHECK_INTERVAL)
            if self.scanning and manager is not None:
                # Bleak checks power and authorization on start only. After
                # a reset the old peripherals and connections are invalid.
                await manager.wait_until_ready()
                if not manager.central_manager.isScanning():
                    raise RuntimeError("CoreBluetooth stopped scanning unexpectedly")

    def advertisement_received(self, device: Any, advertisement: Any) -> None:
        # Bleak also retains every peripheral and its last advertisement.
        # We connect from the bounded cache below, never Bleak's history.
        backend = getattr(self.scanner, "_backend", None)
        if backend is not None and len(backend.seen_devices) >= MAX_DEVICES:
            backend.seen_devices.clear()
        try:
            address = device_address(device.address, self.use_bdaddr)
            data = advertisement_bytes(advertisement, self.advertisement_omitted)
        except (ValueError, TypeError, OverflowError):
            _LOGGER.exception("Cannot forward Bluetooth advertisement")
            return
        if (
            previous := self.devices.get(address)
        ) is not None and previous.address != device.address:
            _LOGGER.error(
                "Bluetooth identity collision for %s; device ignored", address
            )
            return
        self.devices[address] = device
        self.devices.move_to_end(address)
        while len(self.devices) > MAX_DEVICES:
            self.devices.popitem(last=False)
        self.emit(
            {
                "event": "advertisement",
                "address": address,
                "rssi": advertisement.rssi,
                "addr_type": 0,
                "data": data.hex(),
            },
            lossy=True,
        )

    def advertisement_omitted(self) -> None:
        now = asyncio.get_running_loop().time()
        if self.omission_logged_at is None or now - self.omission_logged_at >= 60:
            _LOGGER.warning(
                "Reconstructed advertisement exceeds the proxy's 62-byte limit; some complete fields were omitted or the name shortened"
            )
            self.omission_logged_at = now

    def respond(self, session: Session, event: str, **fields: Any) -> None:
        self.emit(
            {
                "event": event,
                "slot": session.slot,
                "generation": session.generation,
                **fields,
            }
        )

    def failed_operation(
        self, session: Session, command: dict[str, Any], error: int
    ) -> None:
        fields: dict[str, Any] = {"error": error}
        if "handle" in command:
            fields["handle"] = command["handle"]
        if command["op"] in {"connect", "disconnect"}:
            fields.update(connected=False, mtu=0)
        elif command["op"] == "services":
            fields["services"] = []
        elif command["op"].startswith("read_"):
            fields["data"] = ""
        elif command["op"] == "notify":
            fields["enabled"] = False
        self.respond(session, RESPONSE_EVENTS[command["op"]], **fields)

    async def dispatch(self, command: dict[str, Any]) -> bool:
        operation = command.get("op")
        if operation == "shutdown":
            return False
        if operation in {"start_scan", "stop_scan"}:
            await self.set_scanning(operation == "start_scan")
            return True
        if operation not in RESPONSE_EVENTS:
            raise ValueError(f"Unknown bridge operation: {operation}")
        slot = command.get("slot")
        generation = command.get("generation")
        if type(slot) is not int or not 0 <= slot < MAX_SLOTS:
            raise ValueError("Invalid Bluetooth connection slot")
        if type(generation) is not int or not 0 <= generation <= 0xFFFFFFFF:
            raise ValueError("Invalid Bluetooth connection generation")
        previous = self.sessions.get(slot)
        if operation == "connect":
            session = Session(slot, generation)
            if previous is not None and generation <= previous.generation:
                self.failed_operation(session, command, ERROR_DISCONNECTED)
                return True
            address = command.get("address", "")
            if not isinstance(address, str) or not re.fullmatch(
                "[0-9A-F]{12}", address
            ):
                self.failed_operation(session, command, ERROR_GENERAL)
                return True
            self.sessions[slot] = session
            if previous is not None:
                previous.closing = True
                if previous.task is not None and not previous.task.cancelling():
                    previous.task.cancel()
            session.previous = previous
            session.task = asyncio.create_task(
                self.run_session(session, previous, address)
            )
            return True
        if previous is None or previous.generation != generation or previous.closing:
            self.failed_operation(
                Session(slot, generation), command, ERROR_DISCONNECTED
            )
        elif operation == "disconnect":
            previous.closing = True
            if previous.task is not None and not previous.task.cancelling():
                previous.task.cancel()
            task = asyncio.create_task(self.disconnect_session(previous))
            self.cleanup_tasks.add(task)
            task.add_done_callback(self.cleanup_tasks.discard)
        else:
            try:
                previous.queue.put_nowait(command)
            except asyncio.QueueFull:
                self.failed_operation(previous, command, ERROR_GENERAL)
        return True

    def disconnected(self, session: Session) -> None:
        if self.sessions.get(session.slot) is not session or session.closing:
            return
        session.closing = True
        self.respond(session, "connection", connected=False, mtu=0, error=0)
        if session.task is not None and not session.task.cancelling():
            session.task.cancel()

    async def release_session(self, session: Session) -> int:
        if session.task is not None and session.task is not asyncio.current_task():
            if not session.task.cancelling():
                session.task.cancel()
            await asyncio.gather(session.task, return_exceptions=True)
        if session.cleanup_task is None:
            session.cleanup_task = asyncio.create_task(self.cleanup_session(session))
        return await asyncio.shield(session.cleanup_task)

    async def cleanup_session(self, session: Session) -> int:
        if session.previous is not None:
            await self.release_session(session.previous)
            session.previous = None
        if (client := session.client) is not None:
            try:
                async with asyncio.timeout(DISCONNECT_TIMEOUT):
                    await disconnect_client(client)
            except Exception as error:
                _LOGGER.exception("Disconnect failed for slot %s", session.slot)
                return error_code(error)
            finally:
                session.client = None
        return 0

    async def disconnect_session(self, session: Session) -> None:
        error = await self.release_session(session)
        self.respond(session, "connection", connected=False, mtu=0, error=error)

    async def run_session(
        self, session: Session, previous: Session | None, address: str
    ) -> None:
        try:
            if previous is not None:
                await self.release_session(previous)
                session.previous = None
            if (device := self.devices.get(address)) is None:
                raise ConnectionError("Device has not been discovered by this Mac")
            session.client = self.client_factory(
                device,
                disconnected_callback=lambda _client: self.disconnected(session),
                timeout=CONNECT_TIMEOUT,
            )
            async with asyncio.timeout(CONNECT_TIMEOUT):
                await session.client.connect()
            if session.closing or self.sessions.get(session.slot) is not session:
                return
            self.respond(
                session,
                "connection",
                connected=True,
                mtu=session.client.mtu_size,
                error=0,
            )
            while not session.closing:
                command = await session.queue.get()
                try:
                    async with asyncio.timeout(self.operation_timeout):
                        await self.perform(session, command)
                except Exception as error:
                    _LOGGER.exception("Bluetooth operation %s failed", command["op"])
                    self.failed_operation(session, command, error_code(error))
                    if (
                        isinstance(error, (TimeoutError, ConnectionError))
                        or session.closing
                        or not session.client.is_connected
                    ):
                        session.closing = True
                        await self.release_session(session)
                        self.respond(
                            session,
                            "connection",
                            connected=False,
                            mtu=0,
                            error=error_code(error),
                        )
                        return
                finally:
                    session.queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _LOGGER.exception("Bluetooth connection failed")
            self.respond(
                session, "connection", connected=False, mtu=0, error=error_code(error)
            )
        finally:
            session.closing = True
            await self.release_session(session)

    async def set_notify(self, session: Session, handle: int, enabled: bool) -> None:
        if enabled == (handle in session.notifications):
            return
        if enabled:

            def notified(_characteristic: Any, value: bytearray) -> None:
                if (
                    self.sessions.get(session.slot) is session
                    and not session.closing
                    and session.notifications.get(handle) is notified
                ):
                    self.respond(
                        session, "notification", handle=handle, data=bytes(value).hex()
                    )

            session.notifications[handle] = notified
            try:
                await session.client.start_notify(handle, notified)
            except BaseException:
                session.notifications.pop(handle, None)
                raise
        else:
            await session.client.stop_notify(handle)
            session.notifications.pop(handle, None)

    async def perform(self, session: Session, command: dict[str, Any]) -> None:
        operation = command["op"]
        client = session.client
        if operation == "pair":
            self.respond(session, "pairing", error=ERROR_UNSUPPORTED)
            return
        if not client.is_connected:
            raise ConnectionError("Bluetooth device disconnected")
        if operation == "services":
            services = [
                {
                    "uuid": service.uuid,
                    "handle": service.handle,
                    "characteristics": [
                        {
                            "uuid": characteristic.uuid,
                            "handle": characteristic.handle,
                            "properties": sum(
                                PROPERTY_BITS.get(prop, 0)
                                for prop in set(characteristic.properties)
                            ),
                            "descriptors": [
                                {"uuid": descriptor.uuid, "handle": descriptor.handle}
                                for descriptor in characteristic.descriptors
                            ],
                        }
                        for characteristic in service.characteristics
                    ],
                }
                for service in client.services
            ]
            self.respond(session, "services", services=services, error=0)
            return
        handle = command.get("handle")
        if type(handle) is not int or not 0 < handle <= 0xFFFF:
            raise ValueError("Invalid GATT handle")
        if operation.startswith("read_"):
            if operation == "read_characteristic":
                was_notifying = handle in session.notifications
                if was_notifying:
                    await self.set_notify(session, handle, False)
                try:
                    data = await client.read_gatt_char(handle)
                except (asyncio.CancelledError, TimeoutError):
                    session.closing = True
                    raise
                finally:
                    if was_notifying and not session.closing and client.is_connected:
                        try:
                            async with asyncio.timeout(DISCONNECT_TIMEOUT):
                                await self.set_notify(session, handle, True)
                        except Exception:
                            # The subscriber still expects updates. Force a
                            # reconnect instead of silently losing the stream.
                            session.closing = True
                            raise
            else:
                data = await client.read_gatt_descriptor(handle)
            self.respond(
                session, "read", handle=handle, data=bytes(data).hex(), error=0
            )
        elif operation.startswith("write_"):
            data = bytes.fromhex(command["data"])
            if operation == "write_characteristic":
                response = command.get("response")
                if type(response) is not bool:
                    raise ValueError("Write response must be a boolean")
                await client.write_gatt_char(handle, data, response=response)
            else:
                descriptor = client.services.get_descriptor(handle)
                if descriptor is not None and descriptor.uuid.lower() == CCCD_UUID:
                    if len(data) != 2 or int.from_bytes(data, "little") not in (
                        0,
                        1,
                        2,
                    ):
                        raise ValueError("Invalid CCCD value")
                    await self.set_notify(
                        session,
                        descriptor.characteristic_handle,
                        bool(int.from_bytes(data, "little")),
                    )
                else:
                    await client.write_gatt_descriptor(handle, data)
            self.respond(session, "write", handle=handle, error=0)
        elif operation == "notify":
            enabled = command.get("enable")
            if type(enabled) is not bool:
                raise ValueError("Notification enable must be a boolean")
            await self.set_notify(session, handle, enabled)
            self.respond(session, "notify", handle=handle, enabled=enabled, error=0)

    async def close(self) -> None:
        # The host can close its socket immediately after sending shutdown.
        # Stop collecting events before awaiting disconnects and don't send
        # scanner state to a peer that is no longer reading.
        for session in self.sessions.values():
            session.closing = True
            if session.task is not None and not session.task.cancelling():
                session.task.cancel()
        try:
            if self.scanning:
                await self.set_scanning(False, report=False)
        finally:
            await asyncio.gather(
                *(self.release_session(session) for session in self.sessions.values()),
                *self.cleanup_tasks,
                return_exceptions=True,
            )


class EventOutput:
    """Bound the output queue and fail explicitly if critical events cannot fit."""

    def __init__(self, limit: int = 512) -> None:
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(limit)
        self.failed = asyncio.Event()
        self.failure: str | None = None

    def emit(self, event: dict[str, Any], *, lossy: bool = False) -> None:
        if self.failed.is_set():
            return
        if lossy and self.queue.qsize() >= max(1, self.queue.maxsize - 64):
            return
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            if not lossy:
                self.failure = "Bluetooth bridge output overflow; connection events cannot be delivered"
                _LOGGER.error(self.failure)
                self.failed.set()

    async def write(self, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                event = await self.queue.get()
                try:
                    writer.write(
                        (json.dumps(event, separators=(",", ":")) + "\n").encode()
                    )
                    async with asyncio.timeout(10):
                        await writer.drain()
                finally:
                    self.queue.task_done()
        except (OSError, TimeoutError) as error:
            self.failure = f"Bluetooth bridge output failed: {error}"
            _LOGGER.exception("Cannot write bridge output")
            self.failed.set()


def corebluetooth_bridge(
    emit: Callable[..., None], *, use_bdaddr: bool
) -> BluetoothBridge:
    if sys.platform != "darwin":
        raise RuntimeError(
            "The host_ble bridge requires macOS and its native Bluetooth adapter"
        )
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError as error:
        raise RuntimeError(
            "Install the host_ble helper dependency: python -m pip install bleak==3.1.0"
        ) from error
    bridge = BluetoothBridge(BleakScanner, BleakClient, emit, use_bdaddr=use_bdaddr)
    if use_bdaddr:
        check_address_support(bridge.scanner)
    return bridge


async def read_commands(reader: asyncio.StreamReader, bridge: BluetoothBridge) -> None:
    while line := await reader.readline():
        command = json.loads(line)
        if not isinstance(command, dict):
            raise TypeError("Bridge commands must be JSON objects")
        if not await bridge.dispatch(command):
            return


async def run(
    use_bdaddr: bool,
    create_bridge: Callable[..., BluetoothBridge] = corebluetooth_bridge,
) -> int:
    output = EventOutput()
    loop = asyncio.get_running_loop()
    input_transport: asyncio.ReadTransport | None = None
    if stat.S_ISSOCK(os.fstat(sys.stdin.fileno()).st_mode):
        # HostBLE dup2s the same socket onto stdin and stdout. A write-pipe
        # transport treats *any* readable data on that socket (including the
        # first GATT request) as a hangup. Use one full-duplex transport.
        sock = socket.fromfd(sys.stdin.fileno(), socket.AF_UNIX, socket.SOCK_STREAM)
        reader, writer = await asyncio.open_connection(sock=sock)
    else:
        # Standalone use with separate command and event pipes.
        transport, protocol = await loop.connect_write_pipe(
            asyncio.streams.FlowControlMixin, sys.stdout.buffer
        )
        writer = asyncio.StreamWriter(transport, protocol, None, loop)
        reader = asyncio.StreamReader()
        input_transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
        )

    output_task = asyncio.create_task(output.write(writer))
    bridge: BluetoothBridge | None = None
    tasks: list[asyncio.Task[Any]] = []
    result = 0
    try:
        bridge = create_bridge(output.emit, use_bdaddr=use_bdaddr)
        await bridge.start()
        tasks = [
            asyncio.create_task(read_commands(reader, bridge)),
            asyncio.create_task(output.failed.wait()),
            asyncio.create_task(bridge.watch_scanner()),
        ]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        if output.failed.is_set():
            raise RuntimeError(output.failure)
    except Exception as error:
        if is_powered_off(error):
            # macOS can turn the radio off during sleep. The host owns the
            # retry timer and reports the outage once across helper restarts.
            output.emit(
                {
                    "event": "error",
                    "reason": "powered_off",
                    "message": "Bluetooth is off. Retrying automatically.",
                }
            )
        else:
            _LOGGER.exception("Bluetooth bridge failed")
            output.emit({"event": "error", "message": str(error)})
        result = 1
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if input_transport is not None:
            input_transport.close()
        if bridge is not None:
            try:
                await bridge.close()
            except Exception:
                _LOGGER.exception("Bluetooth bridge shutdown failed")
                result = 1
        try:
            async with asyncio.timeout(10):
                # If the writer has already failed, no task can drain the queue.
                if not output_task.done():
                    await output.queue.join()
                if output.failure is not None:
                    result = 1
                    if not output_task.done():
                        message = {"event": "error", "message": output.failure}
                        writer.write((json.dumps(message) + "\n").encode())
                        await writer.drain()
        except (OSError, TimeoutError):
            _LOGGER.exception("Could not finish Bluetooth bridge output")
            result = 1
        output_task.cancel()
        await asyncio.gather(output_task, return_exceptions=True)
        writer.close()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--use-bdaddr",
        action="store_true",
        help="Use undocumented macOS MAC lookup instead of synthetic UUID identities",
    )
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        return asyncio.run(run(arguments.use_bdaddr))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
