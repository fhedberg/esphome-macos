"""Install only the local agent component in the upstream test environment."""

import os
from pathlib import Path

from esphome import loader

loader.install_meta_finder(
    Path(os.environ["ESPHOME_MACOS_COMPONENTS"]), allowed_components=["macos_agent"]
)
