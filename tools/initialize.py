"""Generate a unique node identity and API key without clobbering user secrets."""

import base64
import os
import secrets
from pathlib import Path


def initialize(path: Path) -> None:
    address = b"\x02" + secrets.token_bytes(5)
    key = base64.b64encode(secrets.token_bytes(32)).decode()
    data = (
        f'mac_node: "mac-{address.hex()[-8:]}"\n'
        f'mac_identity: "{address.hex(":")}"\n'
        f'mac_api_key: "{key}"\n'
    )
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(data)


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "examples/secrets.yaml"
    try:
        initialize(target)
    except FileExistsError:
        raise SystemExit(
            f"Preserving existing {target}. See AGENT.md for required keys."
        ) from None
    print(f"Generated {target}. Keep this file private and reuse it for upgrades.")
