# Contributing

Use the `main` branch for development. The examples load components from this
checkout. Use simulated controls and an isolated API port during development.

## Run the tests

The test runner needs a Git checkout containing the exact ESPHome commit in
[UPSTREAM.json](UPSTREAM.json). The following commands download only that
revision into the virtual environment.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pip check
revision=$(.venv/bin/python -c 'import json; print(json.load(open("UPSTREAM.json"))["commit"])')
git init .venv/upstream
git -C .venv/upstream fetch --depth=1 https://github.com/esphome/esphome.git "$revision"
.venv/bin/python -m pytest -q tests/test_tools.py
# On a fresh checkout only, generate the ignored example secrets.
.venv/bin/python tools/initialize.py
.venv/bin/esphome config examples/agent.yaml
.venv/bin/esphome config examples/managed.yaml
.venv/bin/esphome config examples/macbook-air.yaml
.venv/bin/python tools/test.py .venv/upstream
```

You can pass an existing ESPHome repository in place of `.venv/upstream`.
The runner extracts the pinned tree into a temporary directory, copies in
the tests and loads the external components from this checkout. It leaves
the upstream checkout and the installed ESPHome package unchanged. Use
`--unit-only` to skip native compilation. Run the real read-only agent check separately.

```bash
.venv/bin/python tools/test.py .venv/upstream --live-agent
```

This checks OS version, hardware model, resource readings, battery status,
a disk rule and refresh over an encrypted API on a temporary port. On macOS
the unit tests send a private Darwin notification to exercise the listener.
The normal integration test simulates controls and the radio together,
including separate power and charging changes during inventory, listener
recovery, failed helper responses, volume requests and Shortcuts. No real power, lock,
package or Shortcut actions are invoked. Service tests simulate launchd.

For a live scan, run this command on a Mac with Bluetooth permission and at
least one nearby BLE advertiser.

```bash
.venv/bin/python tools/test.py .venv/upstream --live-scan
```

The scan runs in a separate host process and waits up to two minutes for a
valid advertisement through the ESPHome API. Home Assistant can keep using
the running proxy. All automated GATT operations use simulated devices.

## Test coverage

| Environment | Verified behavior |
| --- | --- |
| macOS and Linux CI | Configuration validation, native compilation, advertisement encoding, scanner state and mode requests, GATT discovery, cached reconnects, reads, writes, descriptors, notifications, nine concurrent links, cancellation, adapter power loss and helper crash recovery with a simulated Bleak radio |
| Mac with `--live-scan` | CoreBluetooth scanning and advertisement structure through the native API |
| Mac with Home Assistant and Oral-B iO | Live advertisements, service discovery, battery and pressure reads, cached reconnects, slot release and continued scanning |

Physical tests of writes, descriptor operations, notifications, concurrent
links and manual Bluetooth power cycling remain open. The Mac recovered
automatically after a sleep/wake cycle with macOS 27.0.1.
See the [Home Assistant verification steps](CONFIGURATION.md#verify-the-proxy-in-home-assistant)
to repeat the read-only hardware test.

## Source and license

The companion components are adapted from the ESPHome revision recorded in
[UPSTREAM.json](UPSTREAM.json). This repository follows ESPHome's
[license](LICENSE). The C++ runtime uses GPLv3. Python and the remaining
files use the MIT license.

## Changes and reports

- Keep changes to the three vendored components small so they can be compared
  with upstream. When updating ESPHome, keep the revision in `UPSTREAM.json`,
  both requirements files and the test workflow aligned.
- Include a regression test for behavior changes. For hardware reports, include
  the macOS, Python, ESPHome and Home Assistant versions and which test failed.
- Remove inventory reports, app and account names, serial numbers, API keys, IP addresses, device addresses, names and identifying
  advertisement data before sharing logs. Keep local secrets out of Git.
