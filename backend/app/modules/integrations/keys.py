"""Generate a credential-encryption key:  python -m app.modules.integrations.keys [version]

Prints one ``<version>:<base64url key>`` entry for INTEGRATION_ENCRYPTION_KEYS.
Store it like a password (root .env / backend .env / a secrets manager).

Rotation: append the new entry ("v1:...,v2:...") and set
INTEGRATION_ENCRYPTION_ACTIVE_KEY=v2. New tokens are encrypted with v2;
existing ones stay readable with v1 and are re-encrypted with v2 the next time
they are used. Remove v1 only after every connection has synced (or
reconnected) since the rotation.
"""

import sys

from app.modules.integrations.crypto import generate_key


def main() -> int:
    version = sys.argv[1] if len(sys.argv) > 1 else "v1"
    print(f"{version}:{generate_key()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
