# macOS Bluetooth proxy for ESPHome

Use a Mac's built-in Bluetooth Low Energy radio as a Home Assistant Bluetooth
proxy. The ESPHome host process starts a local Python/Bleak helper that uses
CoreBluetooth to scan for advertisements and make active GATT connections.

**Tested on a MacBook Air with Home Assistant and an Oral-B iO toothbrush.**
Home Assistant received live brushing updates through the Mac, discovered GATT
services, read battery and pressure, and reconnected using cached services.
After each poll the proxy released the connection slot and resumed scanning.

The test used macOS 27.0.1, Python 3.14.7, Bleak 3.1.0, ESPHome 2027.1.0-dev
and Home Assistant Core 2026.12.3. See [validation](#development-and-validation)
for the operations tested with simulated devices and the remaining hardware checks.

## External components only

No ESPHome fork or installation patch is required. The bundle includes
`host_ble` and companion overrides for `ble_device_base`,
`bluetooth_connection`, and `bluetooth_proxy`. These register the host scanner
and GATT backend in ESPHome's existing Bluetooth interfaces. They are necessary
because upstream currently has no host Bluetooth backend.

The companion components are based on the exact upstream commit recorded in
[UPSTREAM.json](UPSTREAM.json). Install the pinned requirements. This project
uses an upstream development snapshot and depends on its Bluetooth interfaces.

## Run on your MacBook Air

Use Python 3.12 or later within ESPHome's supported range, and Apple's Command
Line Tools (`xcode-select --install` if they are missing). Run natively on macOS.
Docker on macOS does not provide this CoreBluetooth access.

For a new checkout, install the dependencies first. Wait for the install to
finish and check that all dependencies are present.

```bash
git clone git@github.com:fhedberg/esphome-macos-bluetooth.git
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

The example uses an unencrypted API without authentication. Use it only on a
trusted network. Anyone who can reach the API can access the proxy, including
its GATT operations. The example's locally administered `host.mac_address`
identifies the ESPHome node. Choose a different value for each additional Mac.
CoreBluetooth keeps the controller's hardware address private.

Approve Bluetooth access for the launching Terminal/Python application when
macOS asks. Keep Bluetooth enabled and the Mac awake. Look for
`Bluetooth scanner running` and `Bluetooth helper ready` in the logs.
In Home Assistant, go to **Settings → Devices & services → Add integration →
ESPHome** and enter the Mac's IP address and port `6053`. No key is required.
Permit incoming connections to the program if macOS asks.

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

## Configuration

The example loads this checkout locally. To load the components from a private
Git repository, use the following configuration.

```yaml
external_components:
  - source:
      type: git
      url: git@github.com:fhedberg/esphome-macos-bluetooth.git
      ref: main
    components: [host_ble, ble_device_base, bluetooth_connection, bluetooth_proxy]

host_ble:
  use_bdaddr: true

bluetooth_proxy:
  active: true
  connection_slots: 3
```

The machine building the configuration needs SSH access to this private
repository. There are no GitHub credentials embedded in the configuration.
Use a specific repository commit as `ref` when deploying a fixed revision.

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

## Development and validation

```bash
.venv/bin/python -m pip install -r requirements-test.txt
git init .venv/upstream
git -C .venv/upstream fetch --depth=1 https://github.com/esphome/esphome.git \
  "$(.venv/bin/python -c 'import json; print(json.load(open("UPSTREAM.json"))["commit"])')"
.venv/bin/python tools/test.py .venv/upstream
```

The runner extracts the pinned, unmodified upstream commit into a temporary
directory, adds only this repository's tests, and loads the external components
from this checkout. It never patches the upstream installation. The integration
tests build the active and advertisement-only configurations, run the production
helper with a simulated Bleak radio, and use `aioesphomeapi` to verify scanning,
three concurrent connections, discovery, reads, writes, notifications,
reconnection, and recovery after a helper crash. `--unit-only` skips both builds.

Use the following command on a Mac with a nearby BLE advertiser to verify live scanning.

```bash
.venv/bin/python tools/test.py .venv/upstream --live-scan
```

The live scan runs in a separate host process and waits up to two minutes for
an advertisement through the native API. It checks the payload structure and
leaves Home Assistant's subscription to the running proxy intact.

The automated suite always uses simulated peripherals for GATT. Writes,
descriptor operations, notifications, three simultaneous links and helper
crash recovery have been tested in simulation. Physical tests of those paths,
Mac sleep/wake and Bluetooth power cycling remain open.

Vendored ESPHome files retain their upstream licensing. See [LICENSE](LICENSE).
