"""Exercise the compiled C++ bridge through encrypted ESPHome API calls."""

import asyncio
import base64
import secrets
from pathlib import Path

import pytest


@pytest.mark.asyncio
async def test_macos_agent(yaml_config, run_compiled, api_client_connected):
    helper = Path(__file__).parent / "fixtures" / "macos_agent_helper.py"
    yaml_config = yaml_config.replace(
        "FAKE_RADIO", str(helper.with_name("host_ble_helper.py"))
    )
    psk = base64.b64encode(secrets.token_bytes(32)).decode()
    yaml_config = yaml_config.replace("HELPER_PATH", str(helper)).replace(
        "TEST_KEY", psk
    )
    async with run_compiled(yaml_config), api_client_connected(noise_psk=psk) as client:
        packets = asyncio.Event()
        remove = client.subscribe_bluetooth_le_raw_advertisements(
            lambda batch: packets.set() if batch.advertisements else None
        )
        entities, _ = await client.list_entities_services()
        keys = {item.name: item.key for item in entities}
        states = {}
        client.subscribe_states(lambda s: states.update({s.key: s}))

        async def expect(name, value):
            async with asyncio.timeout(8):
                while True:
                    state = states.get(keys[name])
                    if (
                        state
                        and (
                            None
                            if getattr(state, "missing_state", False)
                            else state.state
                        )
                        == value
                    ):
                        return
                    await asyncio.sleep(0.05)

        await asyncio.wait_for(packets.wait(), timeout=6)
        await expect("Healthy", True)
        await expect("CPU", 23)
        await expect("Plugged In", False)
        await expect("Charging", False)
        await expect("Battery", 83)
        await expect("Locked", False)
        await expect("Volume", 42)
        await expect("Mac Model", "Test Mac")
        await expect("Compliant", True)
        await expect("App OK", True)
        await expect("Version", "2.3")
        client.number_command(keys["Volume"], 67)
        await expect("Result", "volume 67")
        client.button_command(keys["Mute"])
        await expect("Success", False)
        await expect("Result", "Agent helper failed")
        client.button_command(keys["Focus"])
        await expect("Result", "Focus & lights")
        await expect("Success", True)
        client.button_command(keys["Check In"])
        # Signals during a blocking refresh must reach clients independently.
        await expect("Plugged In", True)
        assert not states[keys["Charging"]].state
        await expect("Charging", True)
        await expect("Charging", None)
        assert states[keys["Mac Model"]].state == "Test Mac"
        await expect("Mac Model", "Refreshed Mac")
        await expect("Plugged In", True)
        await expect("Battery", 83)
        await expect("Volume", 42)
        await expect("Compliant", None)
        # A dead listener invalidates only its own entities, then restarts
        # with a fresh snapshot, even with a one-hour sampling interval.
        await asyncio.to_thread(helper.with_suffix(".stop").touch)
        await expect("Healthy", False)
        await expect("Plugged In", None)
        await expect("CPU", 23)
        await expect("Mac Model", "Refreshed Mac")
        await expect("Healthy", True)
        await expect("Plugged In", False)
        await expect("Battery", 84)
        packets.clear()
        await asyncio.wait_for(packets.wait(), timeout=6)
        remove()
