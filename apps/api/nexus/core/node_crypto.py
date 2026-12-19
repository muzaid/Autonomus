"""Ed25519 signing for the local-node protocol.

* The server signs every job envelope with its node-signing key. Nodes pin the server public key
  at registration and refuse any job whose signature, expiry, nonce or grant does not check out.
* Each node holds its own Ed25519 private key; the server stores only the public key. Every node
  request is signed (method, path, timestamp, nonce, body hash), and each result carries a signed
  completion receipt.

The server key comes from NEXUS_NODE_SIGNING_KEY (base64 32-byte seed). When unset it is derived from
NEXUS_JWT_SECRET with a fixed label, so it is stable for as long as that secret is. Rotating either
value means every node must be paired again.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from functools import lru_cache

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from nexus.core.config import get_settings
from nexus.core.security import canonical_json

REQUEST_MAX_SKEW_SECONDS = 120


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def public_key_b64(key: Ed25519PublicKey) -> str:
    return b64(key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def load_public_key(text: str) -> Ed25519PublicKey:
    raw = unb64(text)
    if len(raw) != 32:
        raise ValueError("An Ed25519 public key is 32 bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


def fingerprint(public_key_text: str) -> str:
    """Short, human-comparable fingerprint shown on both the device and the admin screen."""
    digest = hashlib.sha256(unb64(public_key_text)).hexdigest().upper()
    return ":".join(digest[i:i + 4] for i in range(0, 32, 4))


@lru_cache
def server_private_key() -> Ed25519PrivateKey:
    s = get_settings()
    if s.node_signing_key:
        seed = unb64(s.node_signing_key)
        if len(seed) != 32:
            raise ValueError("NEXUS_NODE_SIGNING_KEY must be a base64-encoded 32-byte seed")
    else:
        seed = hmac.new((s.jwt_secret or "").encode(), b"nexus-node-job-signing-v1", hashlib.sha256).digest()
    return Ed25519PrivateKey.from_private_bytes(seed)


def server_public_key_b64() -> str:
    return public_key_b64(server_private_key().public_key())


def sign_server(payload: dict) -> str:
    return b64(server_private_key().sign(canonical_json(payload).encode("utf-8")))


def verify(public_key_text: str, message: bytes, signature_text: str) -> bool:
    try:
        load_public_key(public_key_text).verify(unb64(signature_text), message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def request_message(method: str, path: str, timestamp: str, nonce: str, body: bytes) -> bytes:
    """The exact bytes a node signs for each request. Shared with the node agent."""
    return "\n".join([method.upper(), path, timestamp, nonce, hashlib.sha256(body).hexdigest()]).encode("utf-8")


def receipt_message(receipt: dict) -> bytes:
    return canonical_json(receipt).encode("utf-8")
