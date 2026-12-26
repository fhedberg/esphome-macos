# Contributing

Use the `main` branch for development. The example loads the components from
this checkout, so changes to the helper and host code can be tested locally.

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
.venv/bin/esphome config examples/macbook-air.yaml
.venv/bin/python tools/test.py .venv/upstream
```

You can pass an existing ESPHome repository in place of `.venv/upstream`.
The runner extracts the pinned tree into a temporary directory, copies in
the tests and loads the external components from this checkout. It leaves
the upstream checkout and the installed ESPHome package unchanged. Use
`--unit-only` to skip compilation of the two test configurations.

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
| macOS and Linux CI | Configuration validation, native compilation, advertisement encoding, scanner state, GATT discovery, cached reconnects, reads, writes, descriptors, notifications, three concurrent links, cancellation and helper crash recovery with a simulated Bleak radio |
| Mac with `--live-scan` | CoreBluetooth scanning and advertisement structure through the native API |
| Mac with Home Assistant and Oral-B iO | Live advertisements, service discovery, battery and pressure reads, cached reconnects, slot release and continued scanning |

Physical tests of writes, descriptor operations, notifications, concurrent
links, helper recovery, sleep/wake and Bluetooth power cycling remain open.
See the [Home Assistant verification steps](README.md#verify-the-proxy-in-home-assistant)
to repeat the read-only hardware test.

## Changes and reports

- Keep changes to the three vendored components small so they can be compared
  with upstream. When updating ESPHome, keep the revision in `UPSTREAM.json`,
  both requirements files and the test workflow aligned.
- Include a regression test for behavior changes. For hardware reports, include
  the macOS, Python, ESPHome and Home Assistant versions and which test failed.
- Remove API keys, IP addresses, device addresses, names and identifying
  advertisement data before sharing logs. Keep local secrets out of Git.
