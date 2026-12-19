import logging

import jwt
import pytest

from nexus.core.logging import JsonFormatter, redact
from nexus.core.security import (
    canonical_json,
    create_access_token,
    decode_access_token,
    hash_password,
    payload_hash,
    verify_password,
)


def test_password_hash_roundtrip_and_no_plaintext():
    h = hash_password("Correct-Horse-42-battery")
    assert "Correct-Horse" not in h
    assert verify_password("Correct-Horse-42-battery", h)
    assert not verify_password("correct-horse-42-battery", h)


def test_long_passwords_are_not_truncated():
    base = "A1" + "x" * 80
    h = hash_password(base + "1")
    assert not verify_password(base + "2", h)  # differs after byte 72


def test_canonical_hash_is_order_independent_and_change_sensitive():
    a = {"to": "a@example.com", "subject": "Hi", "cc": ["b", "c"]}
    b = {"cc": ["b", "c"], "subject": "Hi", "to": "a@example.com"}
    assert canonical_json(a) == canonical_json(b)
    assert payload_hash(a) == payload_hash(b)
    assert payload_hash(a) != payload_hash({**a, "to": "evil@example.com"})
    assert payload_hash(a) != payload_hash({**a, "cc": ["c", "b"]})


def test_access_token_roundtrip_and_tamper_rejected():
    import uuid

    t = create_access_token(user_id=uuid.uuid4(), workspace_id=uuid.uuid4(), session_id=uuid.uuid4(), role="owner")
    assert decode_access_token(t)["role"] == "owner"
    header, body, sig = t.split(".")
    with pytest.raises(jwt.PyJWTError):
        decode_access_token(f"{header}.{body}.{sig[:-2]}AA")
    forged = jwt.encode({"sub": "x", "wid": "y", "sid": "z", "typ": "access", "exp": 9999999999}, "wrong", "HS256")
    with pytest.raises(jwt.PyJWTError):
        decode_access_token(forged)


def test_redaction_of_nested_secrets():
    out = redact({"user": "a", "password": "p", "nested": {"api_key": "k", "items": [{"refresh_token": "t"}]}})
    assert out["password"] == "[REDACTED]"
    assert out["nested"]["api_key"] == "[REDACTED]"
    assert out["nested"]["items"][0]["refresh_token"] == "[REDACTED]"
    assert out["user"] == "a"


def test_json_log_formatter_redacts_extras():
    rec = logging.LogRecord("t", logging.INFO, "", 0, "hello", (), None)
    rec.authorization = "Bearer abc"
    line = JsonFormatter().format(rec)
    assert "abc" not in line and "[REDACTED]" in line


def test_production_config_refuses_unsafe_defaults(monkeypatch):
    from nexus.core.config import Settings

    with pytest.raises(ValueError):
        Settings(environment="production", jwt_secret=None)
    with pytest.raises(ValueError):
        Settings(
            environment="production", jwt_secret="s" * 40, bootstrap_token="b", cookie_secure=True,
            database_url="sqlite:///x.db",
        )
    with pytest.raises(ValueError, match="NEXUS_SECRETS_KEY"):
        Settings(
            environment="production", jwt_secret="s" * 40, bootstrap_token="b", cookie_secure=True,
            database_url="postgresql+psycopg://u:p@h/db", secrets_key=None,
        )
    ok = Settings(
        environment="production", jwt_secret="s" * 40, bootstrap_token="b", cookie_secure=True,
        database_url="postgresql+psycopg://u:p@h/db", secrets_key="k" * 44,
    )
    assert ok.environment == "production"
