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
from aioesphomeapi.core import BluetoothConnectionDroppedError, BluetoothGATTAPIError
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
THIRD_ADDRESS = 0xAABBCCDDEE01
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
                if update.state == state:
                    return

    def on_free_slots(free: int, limit: int, allocated: list[int]) -> None:
        free_slots.put_nowait((free, limit, allocated))

    def on_connection(connected: bool, mtu: int, error: int) -> None:
        connection_states.put_nowait((connected, mtu, error))

    async def expect_free(count: int) -> None:
        async with asyncio.timeout(5):
            while True:
                free, limit, _ = await free_slots.get()
                assert limit == 3
                if free == count:
                    return

    async with run_compiled(yaml_config), api_client_connected() as client:
        info = await client.device_info()
        flags = BluetoothProxyFeature(info.bluetooth_proxy_feature_flags)
        assert flags & BluetoothProxyFeature.ACTIVE_CONNECTIONS
        assert flags & BluetoothProxyFeature.REMOTE_CACHING
        assert flags & BluetoothProxyFeature.RAW_ADVERTISEMENTS
        assert not flags & (
            BluetoothProxyFeature.PAIRING
            | BluetoothProxyFeature.CACHE_CLEARING
            | BluetoothProxyFeature.CONNECTION_PARAMS_SETTING
            | BluetoothProxyFeature.FEATURE_STATE_AND_MODE
        )
        remove_scanner = client.subscribe_bluetooth_scanner_state(scanner.put_nowait)
        remove_advertisements = client.subscribe_bluetooth_le_raw_advertisements(
            advertisements.put_nowait
        )
        remove_slots = client.subscribe_bluetooth_connections_free(on_free_slots)
        await expect_scanner(BluetoothScannerState.RUNNING)
        await expect_free(3)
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
        await expect_free(2)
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
        await expect_free(3)
        remove_connection = await client.bluetooth_device_connect(
            ADDRESS, on_connection, feature_flags=flags, has_cache=True, address_type=0
        )
        assert await wait_or_fail(connection_states.get()) == (True, 185, 0)
        await expect_free(2)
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

        remove_second = await client.bluetooth_device_connect(
            SECOND_ADDRESS,
            lambda connected, mtu, error: None,
            feature_flags=flags,
            has_cache=True,
            address_type=0,
        )
        await expect_free(1)
        remove_third = await client.bluetooth_device_connect(
            THIRD_ADDRESS,
            lambda connected, mtu, error: None,
            feature_flags=flags,
            has_cache=True,
            address_type=0,
        )
        await expect_free(0)
        await client.bluetooth_gatt_write(THIRD_ADDRESS, 2, b"\x10", response=True)
        assert await client.bluetooth_gatt_read(THIRD_ADDRESS, 2) == b"\x10"
        assert await client.bluetooth_gatt_read(SECOND_ADDRESS, 2) == b"\x2a"
        assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x37"
        await client.bluetooth_device_disconnect(THIRD_ADDRESS)
        remove_third()
        await expect_free(1)
        await client.bluetooth_device_disconnect(SECOND_ADDRESS)
        remove_second()
        await expect_free(2)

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
        await expect_free(3)
        # CoreBluetooth can look up a peripheral even when the API request
        # omits the public/random address type.
        client._get_connection().send_message(
            BluetoothDeviceRequest(
                address=PENDING_ADDRESS,
                request_type=BluetoothDeviceRequestType.CONNECT_V3_WITH_CACHE,
            )
        )
        await expect_free(2)
        await client.bluetooth_device_disconnect(PENDING_ADDRESS)
        await expect_free(3)
        remove_connection = await client.bluetooth_device_connect(
            ADDRESS, on_connection, feature_flags=flags, has_cache=True, address_type=0
        )
        assert await wait_or_fail(connection_states.get()) == (True, 185, 0)
        await expect_free(2)
        assert await client.bluetooth_gatt_read(ADDRESS, 2) == b"\x2a"
        with pytest.raises((BluetoothGATTAPIError, BluetoothConnectionDroppedError)):
            await client.bluetooth_gatt_read(ADDRESS, 65534)
        assert await wait_or_fail(connection_states.get()) == (False, 0, -1)
        await expect_free(3)
        assert (await client.device_info()).name == "host-ble-proxy"
        remove_connection()
        await expect_scanner(BluetoothScannerState.IDLE)
        # The host periodically respawns the helper. The API subscription
        # must survive and the new radio must accept a fresh connection.
        await expect_scanner(BluetoothScannerState.RUNNING, timeout=40)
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
