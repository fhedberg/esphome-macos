"""Opt-in real Mac smoke test. No session controls or local inventory files."""

import asyncio
import base64
import platform
import plistlib
import secrets
import subprocess

import pytest


@pytest.mark.asyncio
async def test_macos_agent_live(yaml_config, run_compiled, api_client_connected):
    psk = base64.b64encode(secrets.token_bytes(32)).decode()
    async with (
        run_compiled(yaml_config.replace("TEST_KEY", psk)),
        api_client_connected(noise_psk=psk) as client,
    ):
        entities, _ = await client.list_entities_services()
        names = {item.key: item.name for item in entities}
        states = {}
        batteries = plistlib.loads(
            await asyncio.to_thread(
                subprocess.check_output,
                ["/usr/sbin/ioreg", "-r", "-c", "AppleSmartBattery", "-a"],
            )
        )
        client.subscribe_states(
            lambda item: states.update(
                {
                    names[item.key]: None
                    if getattr(item, "missing_state", False)
                    else item.state
                }
            )
        )
        async with asyncio.timeout(12):
            while not states.get("Healthy") or not states.get("Uptime"):
                await asyncio.sleep(0.05)
            assert states["Version"] == platform.mac_ver()[0]
            assert states["Model"] not in ("", "unknown")
            assert 0 < states["Memory"] <= 100
            assert 0 <= states["CPU"] <= 100
            assert states["Disk"] >= 0
            assert states["Compliant"]
            if batteries:
                assert states["Charging"] == batteries[0]["IsCharging"]
                assert states["Plugged In"] == batteries[0]["ExternalConnected"]
                assert 0 <= states["Battery"] <= 100
            client.button_command(
                next(item.key for item in entities if item.name == "Refresh")
            )
            while not states.get("Refreshed"):
                await asyncio.sleep(0.05)
