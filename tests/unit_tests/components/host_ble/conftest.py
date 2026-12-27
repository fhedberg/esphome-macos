"""Load the custom component package when testing an unmodified ESPHome checkout."""

import os
from pathlib import Path

from esphome import loader

if components_path := os.environ.get("ESPHOME_MACOS_COMPONENTS"):
    loader.install_meta_finder(
        Path(components_path),
        allowed_components=[
            "host_ble",
            "ble_device_base",
            "bluetooth_connection",
            "bluetooth_proxy",
        ],
    )
