# macOS Bluetooth proxy for ESPHome

[![Tests](https://github.com/fhedberg/esphome-macos-bluetooth/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/fhedberg/esphome-macos-bluetooth/actions/workflows/test.yml)
[Release notes](CHANGELOG.md) · [Development](CONTRIBUTING.md) · [License](LICENSE)

Use a Mac's built-in Bluetooth Low Energy radio as a Home Assistant Bluetooth
proxy. The native ESPHome host process starts a Python helper that uses Bleak
and CoreBluetooth to forward advertisements and connect to nearby BLE devices.
This is an independent external component. It requires no ESPHome fork.

> [!WARNING]
> The [example](examples/macbook-air.yaml) exposes an **unencrypted,
> unauthenticated API** on TCP port `6053`. Anyone who can reach it can
> initiate Bluetooth connections and writes. Use it only on a trusted network
> and restrict access to Home Assistant. For other deployments, configure
> [ESPHome API encryption](https://esphome.io/components/api/#configuration-variables).

## Hardware validation

With a MacBook Air as the proxy, Home Assistant received live brushing updates
from an Oral-B iO toothbrush, discovered GATT services, read battery and pressure,
and reconnected using cached services. After each poll the proxy released the
connection slot and resumed scanning.

The test used macOS 27.0.1, Python 3.14.7, Bleak 3.1.0, ESPHome 2027.1.0-dev
and Home Assistant Core 2026.12.3. See [validation](CONTRIBUTING.md#test-coverage)
for the operations tested with simulated devices and the remaining hardware checks.

## Run on your Mac

Use Python 3.12–3.15 (tested with 3.14) and Apple's Command Line Tools
(`xcode-select --install`).
Run natively on macOS. Docker on macOS does not provide this CoreBluetooth
access. Install the pinned requirements, which include a development snapshot
of ESPHome. Other ESPHome releases may have incompatible Bluetooth interfaces.

```bash
git clone --branch v0.1.0 --depth 1 https://github.com/fhedberg/esphome-macos-bluetooth.git
cd esphome-macos-bluetooth
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
```

Run the proxy from the repository directory. Leave the terminal open while
using it. Press Ctrl+C to stop.

```bash
.venv/bin/esphome run examples/macbook-air.yaml
```

Approve Bluetooth access for the launching Terminal/Python application when
macOS asks. Keep Bluetooth enabled and the Mac awake. Look for
`Bluetooth scanner running` and `Bluetooth helper ready` in the logs.
In Home Assistant, go to **Settings → Devices & services → Add integration →
ESPHome** and enter the Mac's IP address and port `6053`. No key is required.
Permit incoming connections to the program if macOS asks.

For each additional Mac, choose a unique `esphome.name` and `host.mac_address`.
The locally administered address identifies the proxy in Home Assistant.
CoreBluetooth keeps the controller's hardware address private.

The Python executable and helper path are recorded at build time. Build on the
Mac that will run the proxy, and retain its virtual environment and this
checkout. Moving either requires rebuilding. `host_ble.python_executable` and
`host_ble.helper_path` can explicitly select other absolute paths.

## Verify the proxy in Home Assistant

1. In **Settings → Devices & services → Bluetooth**, open the advertisement
   monitor. Check for fresh packets with `macbook-air-proxy` as the source.
   A nearby advertiser only gets entities if an integration understands its data.
2. To repeat the hardware test, wake a supported toothbrush and add the
   [Oral-B integration](https://www.home-assistant.io/integrations/oralb/).
   Start brushing and watch the state, duration, mode, pressure and sector
   sensors. A fresh battery reading confirms an active GATT read.
3. Check the Mac's log for `Discovery finished` on first connection and
   `Connected with cached services` on a later poll. A short connection followed
   by `Disconnected, reason=0x00, freeing slot` is expected after a successful
   read. If every attempt disconnects before discovery and sensor values stay
   stale, check the device's range and whether another app is holding the link.

Only one API client can subscribe to Bluetooth advertisements at a time.
A second subscriber replaces Home Assistant and releases any active links.
Use Home Assistant's monitor while the proxy is in service. If a separate test
client took over, disconnect it and reload the proxy's ESPHome entry.

## Use in an existing ESPHome host configuration

The example loads this checkout locally. To fetch the same release from GitHub,
add the following to a macOS configuration with `esphome`, `host` and `api`
already configured. Install the same [Python dependencies](requirements.txt)
in the environment running ESPHome.

```yaml
external_components:
  - source: github://fhedberg/esphome-macos-bluetooth@v0.1.0
    refresh: never
    components: [host_ble, ble_device_base, bluetooth_connection, bluetooth_proxy]

host_ble:
  use_bdaddr: true

bluetooth_proxy:
  active: true
  connection_slots: 3
```

Load all four components together. The three companion overrides register the
host scanner and GATT backend in ESPHome's existing Bluetooth interfaces.
Keep the downloaded component directory available while the proxy runs.

`active: false` builds an advertisement-only proxy. Active mode supports one
to three simultaneous connections. Both modes use active scanning. CoreBluetooth
does not support passive scanning.

## macOS limits

- **Device identities** — `use_bdaddr: true` requests real device MAC addresses
  through Bleak's undocumented CoreBluetooth address lookup. macOS updates can
  break it, and devices without a returned address may be omitted. This is
  necessary for normal MAC-based Home Assistant identity and shared proxy use.
  `use_bdaddr: false` explicitly selects locally administered synthetic
  addresses derived from Mac-local peripheral UUIDs. Those do not match an
  ESP32 proxy's device identities. There is no silent fallback between modes.
- **Advertisements** — Fields are reconstructed from CoreBluetooth's parsed
  data. They are not original over-the-air packets. Manufacturer data, service
  data, service UUIDs, names, and transmit power are forwarded when available.
  The proxy API has a 62-byte payload limit. Oversized fields are omitted,
  UUID lists may be marked incomplete, and names may be shortened at UTF-8
  character boundaries. CoreBluetooth does not expose address type, so the
  protocol's address-type value is a placeholder.
- **GATT** — The proxy supports discovery, characteristic and descriptor reads
  and writes, notifications, and concurrent connections. CoreBluetooth manages
  pairing. Access to protected characteristics may cause a macOS pairing prompt.
  Explicit pairing/unpairing, controller cache clearing, and connection
  interval control are not advertised as supported.
- **Reads while subscribed** — CoreBluetooth reports reads and notifications
  through the same callback. The helper temporarily pauses notifications for
  a read, then restores them. Notifications arriving during that pause may be
  missed. CCCD operations are translated into CoreBluetooth subscription calls.
- **Recovery** — The helper checks adapter availability and scanner state every
  five seconds. If the adapter stops or the helper exits, the host fails pending
  operations and frees the connection slots. It checks every 30 seconds whether
  the helper needs restarting. The API client can stay connected during recovery.
  Devices must advertise again before the new helper can connect to them.

Only BLE is supported. This does not proxy Bluetooth Classic audio, keyboards,
or the Mac's complete Bluetooth controller.

See the [ESPHome host platform](https://esphome.io/components/host/),
[upstream proxy support](https://esphome.io/components/bluetooth_proxy/),
[Bleak macOS limitations](https://bleak.readthedocs.io/en/latest/backends/macos.html), and
[experimental address lookup](https://bleak.readthedocs.io/en/latest/api/args.html#bleak.args.corebluetooth.CBScannerArgs.use_bdaddr).

## Source and license

The companion components are adapted from the ESPHome revision recorded in
[UPSTREAM.json](UPSTREAM.json). This repository follows ESPHome's
[license](LICENSE). The C++ runtime uses GPLv3. Python and the remaining
files use the MIT license.
