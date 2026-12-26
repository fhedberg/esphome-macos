# macOS Bluetooth proxy for ESPHome

An experimental ESPHome external-component bundle for using a Mac's built-in
Bluetooth Low Energy radio as a Home Assistant Bluetooth proxy. It forwards
advertisements and implements active GATT connections through CoreBluetooth,
using a local Python/Bleak helper started by the ESPHome host process.

**Mac hardware validation is pending.** Linux host compilation, configuration
validation, mocked CoreBluetooth tests, and an end-to-end native API test with
a simulated radio pass. This is not a claim of full ESP32 feature parity.

## External components only

No ESPHome fork or installation patch is required. The bundle contains
`host_ble` and three companion overrides: `ble_device_base`,
`bluetooth_connection`, and `bluetooth_proxy`. These register the host scanner
and GATT backend in ESPHome's existing Bluetooth interfaces. They are necessary
because upstream currently has no host Bluetooth backend.

The companion components are based on the exact upstream commit recorded in
[UPSTREAM.json](UPSTREAM.json). Install the pinned requirements; arbitrary
ESPHome releases are not supported. The current pin is an unmodified upstream
development snapshot, not the stable 2026.12 release.

## Run on your MacBook Air

Use Python 3.12 or later within ESPHome's supported range, and Apple's Command
Line Tools (`xcode-select --install` if they are missing). Run natively on macOS;
Docker on macOS does not provide this CoreBluetooth access.

```bash
git clone git@github.com:fhedberg/esphome-macos-bluetooth.git
cd esphome-macos-bluetooth
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
umask 077
printf 'api_encryption_key: %s\n' "$(openssl rand -base64 32)" > examples/secrets.yaml
.venv/bin/esphome run examples/macbook-air.yaml
```

The key file is ignored by Git. Keep it: Home Assistant needs that encryption
key when adding the proxy. The example's locally administered `host.mac_address`
identifies the ESPHome node; choose a different value for each additional Mac.
It is not the Bluetooth controller's hardware address.

Approve Bluetooth access for the launching Terminal/Python application when
macOS asks. Keep Bluetooth enabled and the Mac awake. Add the Mac's IP address
and port `6053` through Home Assistant's ESPHome integration, using the key in
`examples/secrets.yaml`. Host mode may need manual addition instead of mDNS
discovery. Permit incoming connections to the program if macOS asks.

The Python executable and helper path are recorded at build time. Build on the
Mac that will run the proxy, and retain its virtual environment and this
checkout. Moving either requires rebuilding. `host_ble.python_executable` and
`host_ble.helper_path` can explicitly select other absolute paths.

## Configuration

The example loads this checkout locally. An authenticated Git clone can also
be loaded directly:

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
to three simultaneous connections. Scanning is always active; changing scan
mode to passive is unsupported and does not change the actual scanner mode.

## macOS limits

- **Device identities:** `use_bdaddr: true` requests real device MAC addresses
  through Bleak's undocumented CoreBluetooth address lookup. macOS updates can
  break it, and devices without a returned address may be omitted. This is
  necessary for normal MAC-based Home Assistant identity and shared proxy use.
  `use_bdaddr: false` explicitly selects locally administered synthetic
  addresses derived from Mac-local peripheral UUIDs. Those do not match an
  ESP32 proxy's device identities. There is no silent fallback between modes.
- **Advertisements:** fields are reconstructed from CoreBluetooth's parsed
  data. They are not original over-the-air packets. Manufacturer data, service
  data, service UUIDs, names, and transmit power are forwarded when available.
  The existing proxy API has a 62-byte payload limit; complete fields that do
  not fit are omitted with a rate-limited diagnostic, and names may be
  shortened. CoreBluetooth does not expose address type, so the protocol's
  address-type value is a placeholder.
- **GATT:** discovery, characteristic and descriptor reads/writes, notifications,
  and concurrent connections are implemented. CoreBluetooth manages pairing;
  access to protected characteristics may cause a macOS pairing prompt.
  Explicit pairing/unpairing, controller cache clearing, and connection
  interval control are not advertised as supported.
- **Reads while subscribed:** CoreBluetooth reports reads and notifications
  through the same callback. The helper temporarily pauses notifications for
  a read, then restores them. Notifications arriving during that pause may be
  missed. CCCD operations are translated into CoreBluetooth subscription calls.
- **Lifecycle:** helper loss fails pending operations and disconnects their
  slots. The host retries starting the helper after 30 seconds. Operation and
  connection deadlines prevent indefinitely occupied slots. Shutdown closes
  the helper connection; the helper then stops scanning and releases devices.

Only BLE is supported. This does not proxy Bluetooth Classic audio, keyboards,
or the Mac's complete Bluetooth controller.

References: [ESPHome host platform](https://esphome.io/components/host/),
[upstream proxy support](https://esphome.io/components/bluetooth_proxy/),
[Bleak macOS limitations](https://bleak.readthedocs.io/en/latest/backends/macos.html),
[experimental address lookup](https://bleak.readthedocs.io/en/latest/api/args.html#bleak.args.corebluetooth.CBScannerArgs.use_bdaddr).

## Development and validation

```bash
.venv/bin/python -m pip install -r requirements-test.txt
git clone https://github.com/esphome/esphome.git ../esphome
.venv/bin/python tools/test.py ../esphome
```

The runner extracts the pinned, unmodified upstream commit into a temporary
directory, adds only this repository's tests, and loads the external components
from this checkout. It never patches the upstream installation. The integration
test builds and launches native ESPHome with a simulated Bluetooth helper,
then uses `aioesphomeapi` for advertisements, discovery, reads, writes,
notifications, reconnection, and helper failure. `--unit-only` skips that build.

Before relying on the proxy, test on the target Mac: authorize Bluetooth,
confirm a known sensor's real address and advertisement data, read/write a
GATT characteristic, receive notifications, reconnect, and exercise sleep/wake
and Bluetooth power cycling. Those real-radio checks have not run yet.

Vendored ESPHome files retain their upstream licensing; see [LICENSE](LICENSE).
