"""Encryption at rest for integration credentials.

Credentials are encrypted with Fernet (AES-128-CBC + HMAC-SHA256) before they reach the database.
`NEXUS_SECRETS_KEY` holds one or more comma-separated keys: the first encrypts, all of them decrypt,
so a key can be rotated by putting the new key first and re-saving (or re-encrypting) credentials.
Outside production, when no key is set, a key is derived from `NEXUS_JWT_SECRET` with HKDF.

Plaintext never leaves this module except to the connector that needs it for one call.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from nexus.core.config import get_settings


class SecretsUnavailable(RuntimeError):
    """Saved credentials can't be decrypted with the configured keys."""


def _derived_key(jwt_secret: str) -> bytes:
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"nexus-secrets-v1", info=b"integration-credentials")
    return base64.urlsafe_b64encode(raw.derive(jwt_secret.encode()))


def _keys() -> list[bytes]:
    s = get_settings()
    if s.secrets_key:
        keys = [k.strip().encode() for k in s.secrets_key.split(",") if k.strip()]
    else:
        keys = [_derived_key(s.jwt_secret or "")]
    for k in keys:
        Fernet(k)  # raises ValueError for a malformed key (fails loudly at first use)
    return keys


def key_id() -> str:
    """Short, non-reversible identifier of the current encryption key (stored next to ciphertext)."""
    return hashlib.sha256(_keys()[0]).hexdigest()[:12]


def encrypt(values: dict[str, Any]) -> str:
    box = MultiFernet([Fernet(k) for k in _keys()])
    return box.encrypt(json.dumps(values, separators=(",", ":")).encode()).decode()


def decrypt(token: str) -> dict[str, Any]:
    box = MultiFernet([Fernet(k) for k in _keys()])
    try:
        return json.loads(box.decrypt(token.encode()))
    except InvalidToken as exc:
        raise SecretsUnavailable(
            "Saved credentials can't be decrypted with the current NEXUS_SECRETS_KEY. Enter them again."
        ) from exc


def rotate(token: str) -> str:
    """Re-encrypt a ciphertext under the current (first) key."""
    box = MultiFernet([Fernet(k) for k in _keys()])
    try:
        return box.rotate(token.encode()).decode()
    except InvalidToken as exc:
        raise SecretsUnavailable("Saved credentials can't be decrypted with any configured key") from exc
