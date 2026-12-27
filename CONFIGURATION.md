# Bluetooth configuration and troubleshooting

Use [managed.yaml](examples/managed.yaml) for the agent and Bluetooth proxy
with API encryption. The [Bluetooth-only example](examples/macbook-air.yaml)
uses a plaintext API. Restrict its network access or enable encryption.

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

The Mac reports its scanner state and actual mode to Home Assistant. When
Home Assistant requests automatic scanning, CoreBluetooth stays active even
during a requested passive window. Older builds such as v0.1.0 can show
**No scanning** while forwarding packets because they omit the scanner
status capability. Check for fresh packets in the advertisement monitor.
The counter shows GATT slots in use, so `0/3` means all three slots are free.

During sleep macOS can power down the Bluetooth radio. The host retries
automatically. Look for `Bluetooth scanner running` and `Bluetooth helper ready`
after wake. A manual restart is usually unnecessary.

Only one API client can subscribe to Bluetooth advertisements at a time.
A second subscriber replaces Home Assistant and releases any active links.
Use Home Assistant's monitor while the proxy is in service. If a separate test
client took over, disconnect it and reload the proxy's ESPHome entry.

## Use in an existing ESPHome host configuration

The [example](examples/macbook-air.yaml) loads this checkout locally. To use
the current branch from GitHub, add the following to a macOS configuration
with `esphome`, `host` and `api` already configured. Install the same
[Python dependencies](requirements.txt) in the environment running ESPHome.

```yaml
external_components:
  - source: github://fhedberg/esphome-macos@main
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

`active: false` builds an advertisement-only proxy. With `active: true`,
`connection_slots` accepts 1–9, matching the ESP32 configuration range.
The default is three. The practical number of concurrent connections depends
on the Mac and peripherals. Both settings use active scanning.

For named slots, use `connections` in place of `connection_slots`. As on
ESP32, the length of an explicit list determines the slot count. All slots
use the proxy's BLE hub.

```yaml
bluetooth_proxy:
  active: true
  connections:
    - id: first_slot
    - id: second_slot
```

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
