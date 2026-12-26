# Changelog

## v0.1.0 — 2026-12-26

First release of the native macOS Bluetooth proxy for ESPHome.

- Forward BLE advertisements from CoreBluetooth to Home Assistant with a
  Python/Bleak helper started by ESPHome.
- Use up to three active GATT connections for service discovery, reads,
  writes and notifications, or run in advertisement-only mode.
- Recover from lost links and helper exits while keeping the ESPHome API
  available.
- Run the [Mac example](examples/macbook-air.yaml) with the pinned ESPHome
  development snapshot and Bleak 3.1.0.

Home Assistant received live Oral-B iO advertisements, read battery and
pressure, and reconnected using cached services. See the
[test coverage](CONTRIBUTING.md#test-coverage) for the simulated operations.

The example's API is unencrypted and unauthenticated. Restrict it to a
trusted network. Real device addresses depend on an undocumented macOS API.
