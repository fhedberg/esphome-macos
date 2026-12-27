"""Exercise the external host Bluetooth proxy through the native API."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from aioesphomeapi import BluetoothProxyFeature
from aioesphomeapi.api_pb2 import (
    BluetoothDeviceRequest,
    BluetoothGATTWriteRequest,
    BluetoothGATTWriteResponse,
    BluetoothLERawAdvertisementsResponse,
)
from aioesphomeapi.core import (
    BluetoothConnectionDroppedError,
    BluetoothConnectionParamsAPIError,
    BluetoothGATTAPIError,
)
from aioesphomeapi.model import (
    BluetoothDeviceRequestType,
    BluetoothScannerMode,
    BluetoothScannerState,
    BluetoothScannerStateResponse,
)
import pytest

from .types import APIClientConnectedFactory, RunCompiledFunction
from .wait_utils import wait_or_fail

ADDRESS = 0xAABBCCDDEEFF
SECOND_ADDRESS = 0xAABBCCDDEE00
SLOT_LIMIT = 9
PENDING_ADDRESS = 0xAABBCCDD1122
FIXTURES = Path(__file__).with_name("fixtures")


@pytest.mark.asyncio
async def test_host_ble_scan(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> None:
    """Verify the scan-only binary, optionally using the real Mac radio."""
    live = os.environ.get("ESPHOME_MACOS_LIVE_SCAN") == "1"
    if not live:
        yaml_config = yaml_config.replace(
            "host_ble:", f"host_ble:\n  helper_path: {FIXTURES / 'host_ble_helper.py'}"
        )
    advertisements: asyncio.Queue[BluetoothLERawAdvertisementsResponse] = (
        asyncio.Queue()
    )
    async with run_compiled(yaml_config), api_client_connected() as client:
        flags = BluetoothProxyFeature(
            (await client.device_info()).bluetooth_proxy_feature_flags
        )
        assert flags & BluetoothProxyFeature.RAW_ADVERTISEMENTS
        assert flags & BluetoothProxyFeature.FEATURE_STATE_AND_MODE
        assert not flags & (
            BluetoothProxyFeature.ACTIVE_CONNECTIONS
            | BluetoothProxyFeature.REMOTE_CACHING
        )
        remove = client.subscribe_bluetooth_le_raw_advertisements(
            advertisements.put_nowait
        )
        try:
            batch = await wait_or_fail(
                advertisements.get(),
                timeout=120 if live else 5,
                msg="No BLE advertisements received",
            )
            assert batch.advertisements
            for adv in batch.advertisements:
                assert 0 < adv.address < 1 << 48
                assert -127 <= adv.rssi <= 127
                assert len(adv.data) <= 62
                offset = 0
                while offset < len(adv.data):
                    size = adv.data[offset]
                    assert size > 0
                    offset += size + 1
                assert offset == len(adv.data)
        finally:
            remove()


@pytest.mark.asyncio
async def test_host_ble_proxy(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proxy adverts and all GATT operations, isolate slots, and recover helper loss."""
    components = Path(__file__).resolve().parents[2] / "esphome" / "components"
    monkeypatch.setenv(
        "ESPHOME_MACOS_COMPONENTS",
        os.environ.get("ESPHOME_MACOS_COMPONENTS", str(components)),
    )
    helper = FIXTURES / "host_ble_helper.py"
    yaml_config = yaml_config.replace("HOST_BLE_HELPER_PATH", str(helper.resolve()))
    advertisements: asyncio.Queue[BluetoothLERawAdvertisementsResponse] = (
        asyncio.Queue()
    )
    free_slots: asyncio.Queue[tuple[int, int, list[int]]] = asyncio.Queue()
    connection_states: asyncio.Queue[tuple[bool, int, int]] = asyncio.Queue()
    notifications: asyncio.Queue[tuple[int, bytearray]] = asyncio.Queue()
    scanner: asyncio.Queue[BluetoothScannerStateResponse] = asyncio.Queue()

    async def expect_scanner(state: BluetoothScannerState, timeout: int = 5) -> None:
        async with asyncio.timeout(timeout):
            while True:
                update = await scanner.get()
                assert update.mode == BluetoothScannerMode.ACTIVE
                assert update.configured_mode == BluetoothScannerMode.ACTIVE
                if update.state == state:
                    return

    def on_free_slots(free: int, limit: int, allocated: list[int]) -> None:
        free_slots.put_nowait((free, limit, allocated))

    def on_connection(connected: bool, mtu: int, error: int) -> None:
        connection_states.put_nowait((connected, mtu, error))

    async def expect_in_use(count: int) -> None:
        async with asyncio.timeout(5):
            while True:
                free, limit, allocated = await free_slots.get()
                assert limit == SLOT_LIMIT
                if free == limit - count:
                    assert len({addr for addr in allocated if addr}) == count
                    return

    logs: list[str] = []
    warning_cleared = asyncio.Event()

    def capture_log(line: str) -> None:
        logs.append(line)
        if "host_ble cleared Warning flag" in line:
            warning_cleared.set()

    async with (
        run_compiled(yaml_config, line_callback=capture_log),
        api_client_connected() as client,
    ):
        info = await client.device_info()
        flags = BluetoothProxyFeature(info.bluetooth_proxy_feature_flags)
        assert flags & BluetoothProxyFeature.ACTIVE_CONNECTIONS
        assert flags & BluetoothProxyFeature.REMOTE_CACHING
        assert flags & BluetoothProxyFeature.RAW_ADVERTISEMENTS
        assert flags & BluetoothProxyFeature.FEATURE_STATE_AND_MODE
        assert not flags & (
            BluetoothProxyFeature.PAIRING
            | BluetoothProxyFeature.CACHE_CLEARING
            | BluetoothProxyFeature.CONNECTION_PARAMS_SETTING
        )
        remove_scanner = client.subscribe_bluetooth_scanner_state(scanner.put_nowait)
        remove_advertisements = client.subscribe_bluetooth_le_raw_advertisements(
            advertisements.put_nowait
        )
        remove_slots = client.subscribe_bluetooth_connections_free(on_free_slots)
        await expect_scanner(BluetoothScannerState.RUNNING)
        # HA's AUTO policy first requests passive, then active windows.
        # Each request must report the actual mode, even when unchanged.
        for mode in (BluetoothScannerMode.PASSIVE, BluetoothScannerMode.ACTIVE):
            client.bluetooth_scanner_set_mode(mode)
            await expect_scanner(BluetoothScannerState.RUNNING)
        await expect_in_use(0)
        batch = await wait_or_fail(advertisements.get(), msg="No proxy advertisements")
        advertisement = batch.advertisements[0]
        assert advertisement.address == ADDRESS
        assert advertisement.rssi == -42
        assert advertisement.data == bytes.fromhex(
            "05ff4c000102 04160f182a 03030f18 020af8 0a094d6163427269646765"
        )

        remove_connection = await client.bluetooth_device_connect(
            ADDRESS, on_connection, feature_flags=flags, address_type=0
        )
        assert await wait_or_fail(connection_states.get()) == (True, 185, 0)
        await expect_in_use(1)
        pair = await client.bluetooth_device_pair(ADDRESS, timeout=5)
        assert not pair.paired and pair.error == 0x06
        unpair = await client.bluetooth_device_unpair(ADDRESS, timeout=5)
        assert not unpair.success and unpair.error == 0x06
        clear = await client.bluetooth_device_clear_cache(ADDRESS, timeout=5)
        assert not clear.success and clear.error == 0x06
        with pytest.raises(BluetoothConnectionParamsAPIError) as params:
            await client.bluetooth_device_set_connection_params(
                ADDRESS, 12, 24, 0, 400, api_timeout=5
            )
        assert params.value.error_code == 0x06
        services = await client.bluetooth_gatt_get_services(ADDRESS)
        assert len(services.services) == 1
        service = services.services[0]
        assert (service.handle, service.uuid) == (
            1,
            "0000180f-0000-1000-8000-00805f9b34fb",
        )
        characteristic = service.characteristics[0]
        assert (
            characteristic.handle,
            characteristic.uuid,
            characteristic.properties,
        ) == (
            2,
            "00002a19-0000-1000-8000-00805f9b34fb",
            62,
        )
        assert [
            (descriptor.handle, descriptor.uuid)
            for descriptor in characteristic.descriptors
        ] == [
            (3, "00002902-0000-1000-8000-00805f9b34fb"),
            (4, "00002901-0000-1000-8000-00805f9b34fb"),
        ]
        # Match Home Assistant's short polls. Discover once, release the
        # connection, then reuse the saved handle without another services call.
        battery_handle = characteristic.handle
        assert await client.bluetooth_gatt_read(ADDRESS, battery_handle) == b"\x2a"
        await client.bluetooth_device_disconnect(ADDRESS)
        assert await wait_or_fail(connection_states.get()) == (False, 0, 0)
        remove_connection()
        await expect_in_use(0)
        remove_connection = await client.bluetooth_device_connect(
            ADDRESS, on_connection, feature_flags=flags, has_cache=True, address_type=0
        )
        assert await wait_or_fail(connection_states.get()) == (True, 185, 0)
        await expect_in_use(1)
        assert await client.bluetooth_gatt_read(ADDRESS, battery_handle) == b"\x2a"
        await client.bluetooth_gatt_write(ADDRESS, 2, b"\x36", response=True)
        assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x36"
        await client._send_bluetooth_message_await_response(
            ADDRESS,
            2,
            BluetoothGATTWriteRequest(
                address=ADDRESS, handle=2, data=b"\x37", response=False
            ),
            BluetoothGATTWriteResponse,
            5,
        )
        assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x37"
        assert await client.bluetooth_gatt_read_descriptor(ADDRESS, 4) == b"Battery"
        await client.bluetooth_gatt_write_descriptor(ADDRESS, 4, b"Updated")
        assert await client.bluetooth_gatt_read_descriptor(ADDRESS, 4) == b"Updated"

        _, remove_notify = await client.bluetooth_gatt_start_notify(
            ADDRESS,
            2,
            lambda handle, data: notifications.put_nowait((handle, data)),
        )
        assert await wait_or_fail(notifications.get()) == (2, b"\x12\x34")
        await client.bluetooth_gatt_write_descriptor(ADDRESS, 3, b"\x01\x00")
        assert await client.bluetooth_gatt_read_descriptor(ADDRESS, 3) == b"\x01\x00"
        # A read must restore the subscription, including its initial value.
        assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x37"
        assert await wait_or_fail(notifications.get()) == (2, b"\x12\x34")

        for handle, expected_error in [(65535, 10), (65533, 14)]:
            with pytest.raises(BluetoothGATTAPIError) as failure:
                await client.bluetooth_gatt_read(ADDRESS, handle)
            assert failure.value.error.error == expected_error

        # Fill every other slot and keep a different value on each peer.
        peers = {}
        for index in range(SLOT_LIMIT - 1):
            address = SECOND_ADDRESS + index
            peers[address] = await client.bluetooth_device_connect(
                address,
                on_connection,
                feature_flags=flags,
                has_cache=True,
                address_type=0,
            )
            assert await wait_or_fail(connection_states.get()) == (True, 185, 0)
            await expect_in_use(len(peers) + 1)
            await client.bluetooth_gatt_write(address, 2, bytes([index]), response=True)

        # A tenth client should get an immediate refusal without losing a link.
        rejected = await client.bluetooth_device_connect(
            SECOND_ADDRESS + SLOT_LIMIT - 1,
            on_connection,
            feature_flags=flags,
            has_cache=True,
            address_type=0,
            timeout=5,
        )
        assert (await wait_or_fail(connection_states.get()))[0] is False
        rejected()
        assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x37"
        for index, (address, unsubscribe) in enumerate(peers.items()):
            assert await client.bluetooth_gatt_read(address, 2) == bytes([index])
            await client.bluetooth_device_disconnect(address)
            assert await wait_or_fail(connection_states.get()) == (False, 0, 0)
            unsubscribe()
            await expect_in_use(SLOT_LIMIT - index - 1)

        pending_read = asyncio.create_task(client.bluetooth_gatt_read(ADDRESS, 65532))
        await asyncio.sleep(0)
        with pytest.raises(BluetoothGATTAPIError) as failure:
            await client.bluetooth_gatt_read(ADDRESS, 2)
        assert failure.value.error.error == 0x84
        await client.bluetooth_device_disconnect(ADDRESS)
        with pytest.raises(BluetoothGATTAPIError) as failure:
            await pending_read
        assert failure.value.error.error == -1
        assert await wait_or_fail(connection_states.get()) == (False, 0, 0)
        remove_notify()
        remove_connection()
        await expect_in_use(0)
        # CoreBluetooth can look up a peripheral even when the API request
        # omits the public/random address type.
        client._get_connection().send_message(
            BluetoothDeviceRequest(
                address=PENDING_ADDRESS,
                request_type=BluetoothDeviceRequestType.CONNECT_V3_WITH_CACHE,
            )
        )
        await expect_in_use(1)
        await client.bluetooth_device_disconnect(PENDING_ADDRESS)
        await expect_in_use(0)
        remove_connection = await client.bluetooth_device_connect(
            ADDRESS, on_connection, feature_flags=flags, has_cache=True, address_type=0
        )
        assert await wait_or_fail(connection_states.get()) == (True, 185, 0)
        await expect_in_use(1)
        assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x2a"
        # A powered-off adapter and a helper crash both invalidate live links.
        # Keep the API subscription across both helper restarts.
        for handle in (65531, 65534):
            logs.clear()
            warning_cleared.clear()
            with pytest.raises(
                (BluetoothGATTAPIError, BluetoothConnectionDroppedError)
            ):
                await client.bluetooth_gatt_read(ADDRESS, handle)
            assert await wait_or_fail(connection_states.get()) == (False, 0, -1)
            await expect_in_use(0)
            assert (await client.device_info()).name == "host-ble-proxy"
            remove_connection()
            await expect_scanner(
                BluetoothScannerState.STOPPED
                if handle == 65531
                else BluetoothScannerState.FAILED
            )
            await expect_scanner(BluetoothScannerState.STARTING, timeout=40)
            await expect_scanner(BluetoothScannerState.RUNNING, timeout=40)
            if handle == 65531:
                # The PTY and API socket are independent event streams.
                await wait_or_fail(warning_cleared, msg="Power warning did not clear")
                output = "\n".join(logs)
                assert output.count("Bluetooth is off. Retrying automatically.") == 1
                assert "Traceback" not in output
                assert "Bluetooth bridge failed" not in output
            remove_connection = await client.bluetooth_device_connect(
                ADDRESS, on_connection, feature_flags=flags, address_type=0
            )
            assert await wait_or_fail(connection_states.get()) == (True, 185, 0)
            assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x2a"
        await client.bluetooth_device_disconnect(ADDRESS)
        remove_connection()
        remove_slots()
        remove_advertisements()
        remove_scanner()
