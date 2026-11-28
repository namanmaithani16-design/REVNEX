"""Authenticated encryption (AES-256-GCM) for integration secrets.

Why AES-GCM? It gives *confidentiality* (nobody can read the token) and
*integrity* (any change to the ciphertext makes decryption fail), using a
fresh random 96-bit nonce per encryption.

Keys come only from configuration (``INTEGRATION_ENCRYPTION_KEYS``), one or
more ``version:base64url-key`` pairs; ``INTEGRATION_ENCRYPTION_ACTIVE_KEY``
names the one used for NEW encryptions. Every ciphertext row stores the key
version, so old rows stay readable after a new key is added (rotation), and
are re-encrypted with the active key the next time they are written.

Associated data (AAD) binds each ciphertext to where it belongs, e.g.
``credential:<connection id>:access_token``. Copying an encrypted token into
another connection's row therefore fails to decrypt instead of "working".

There is deliberately NO plaintext fallback: without keys, nothing can be
encrypted and integrations report "configuration required".
"""

import base64
import os
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_BYTES = 12
_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


class EncryptionNotConfiguredError(RuntimeError):
    """No usable encryption key: refuse to store secrets."""


class DecryptionError(RuntimeError):
    """Ciphertext is corrupted, was moved to another row, or the key is missing."""


def parse_keys(raw: str) -> dict[str, bytes]:
    """``"v1:<base64url 32 bytes>,v2:<...>"`` -> {"v1": key, "v2": key}."""
    keys: dict[str, bytes] = {}
    for item in (part.strip() for part in raw.split(",")):
        if not item:
            continue
        version, sep, encoded = item.partition(":")
        if not sep or not _VERSION_PATTERN.match(version):
            raise ValueError("Each key must look like 'v1:<base64url-encoded 32-byte key>'.")
        try:
            # validate=True: reject any character outside the base64url alphabet
            # (the default silently skips them, hiding a corrupted key).
            key = base64.b64decode(
                encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
            )
        except ValueError as exc:
            raise ValueError(f"Key {version!r} is not valid base64url.") from exc
        if len(key) != 32:
            raise ValueError(f"Key {version!r} must decode to exactly 32 bytes (AES-256).")
        if version in keys:
            raise ValueError(f"Key version {version!r} is listed twice.")
        keys[version] = key
    if not keys:
        raise ValueError("No encryption keys given.")
    return keys


def generate_key() -> str:
    """A new random key in the configuration format's base64url encoding."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii").rstrip("=")


@dataclass(frozen=True, slots=True)
class Encrypted:
    ciphertext: bytes  # nonce || AES-GCM output (ciphertext + 16-byte tag)
    key_version: str


class CredentialCipher:
    def __init__(self, keys: dict[str, bytes], active_version: str) -> None:
        if active_version not in keys:
            raise ValueError("The active encryption key version is not in the key list.")
        self._keys = {version: AESGCM(key) for version, key in keys.items()}
        self.active_version = active_version

    def encrypt(self, plaintext: str, *, aad: str) -> Encrypted:
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._keys[self.active_version].encrypt(
            nonce, plaintext.encode("utf-8"), aad.encode("utf-8")
        )
        return Encrypted(ciphertext=nonce + sealed, key_version=self.active_version)

    def decrypt(self, ciphertext: bytes, *, key_version: str, aad: str) -> str:
        key = self._keys.get(key_version)
        if key is None:
            raise DecryptionError(f"Encryption key version {key_version!r} is not configured.")
        if len(ciphertext) <= _NONCE_BYTES:
            raise DecryptionError("Ciphertext is too short.")
        try:
            plain = key.decrypt(
                ciphertext[:_NONCE_BYTES], ciphertext[_NONCE_BYTES:], aad.encode("utf-8")
            )
        except InvalidTag as exc:
            raise DecryptionError("Ciphertext failed authentication.") from exc
        return plain.decode("utf-8")

    def needs_reencryption(self, key_version: str) -> bool:
        return key_version != self.active_version


class DisabledCipher:
    """Used when no keys are configured: every operation refuses."""

    active_version = "none"

    def encrypt(self, plaintext: str, *, aad: str) -> Encrypted:
        raise EncryptionNotConfiguredError(
            "INTEGRATION_ENCRYPTION_KEYS is not configured; refusing to store credentials."
        )

    def decrypt(self, ciphertext: bytes, *, key_version: str, aad: str) -> str:
        raise EncryptionNotConfiguredError(
            "INTEGRATION_ENCRYPTION_KEYS is not configured; cannot read credentials."
        )

    def needs_reencryption(self, key_version: str) -> bool:
        return False


Cipher = CredentialCipher | DisabledCipher


def build_cipher(keys_raw: str | None, active_version: str | None) -> Cipher:
    if not keys_raw:
        return DisabledCipher()
    keys = parse_keys(keys_raw)
    return CredentialCipher(keys, active_version or sorted(keys)[-1])


def credential_aad(connection_id: object, field: str) -> str:
    return f"credential:{connection_id}:{field}"


def oauth_state_aad(state_hash: str) -> str:
    return f"oauth_state:{state_hash}"
