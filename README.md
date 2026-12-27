# ESPHome for macOS

Connect your Mac to Home Assistant. Get live power, network and session updates,
track resource usage and inventory, and check security settings. The
[managed example](examples/managed.yaml) adds controls and a Bluetooth proxy.

## Quick start

Install Python 3.12–3.15 and Apple's Command Line Tools on your Mac.
Run these commands from the repository root.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python tools/initialize.py
.venv/bin/python -m esphome run examples/agent.yaml
```

In Home Assistant, add **ESPHome** using the Mac's IP address, port `6053`
and `mac_api_key` from `examples/secrets.yaml`. Keep the key private.

[Agent setup and login service](AGENT.md) · [Bluetooth](CONFIGURATION.md) · [Tests](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
