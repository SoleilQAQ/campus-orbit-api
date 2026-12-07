"""Tests for the platform password hashing helpers (guard bcrypt upgrades)."""

import jwt
import pytest

from app.platform.security import (
    create_access_token,
    decode_token,
    hash_password,
    hash_password_async,
    verify_password,
    verify_password_async,
)
from app.platform.settings import platform_settings

# Produced by the previous lockfile (bcrypt 4.0.1 + passlib 1.9.6).
# It must remain verifiable after upgrades so existing hashes keep working.
LEGACY_HASH = "$2b$12$gmbxtdH5ICN0dZGpeTQXk.RBovP7./oZHS/4g2MWmxaeV.Yks/xwG"


@pytest.fixture(autouse=True)
def _strong_jwt_test_key(monkeypatch):
    """Keep PyJWT's short-HMAC-key warning out of the test output."""
    monkeypatch.setattr(
        platform_settings,
        "jwt_secret_key",
        "test-secret-key-" + "x" * 32,
    )


def test_password_hash_roundtrip():
    hashed = hash_password("secret")
    assert verify_password("secret", hashed)
    assert not verify_password("wrong", hashed)


def test_legacy_password_hash_still_verifies():
    assert verify_password("secret", LEGACY_HASH)
    assert not verify_password("wrong", LEGACY_HASH)


@pytest.mark.asyncio
async def test_async_password_hash_roundtrip():
    hashed = await hash_password_async("secret")
    assert await verify_password_async("secret", hashed)
    assert not await verify_password_async("wrong", hashed)


def test_jwt_roundtrip():
    token = create_access_token("user-1", "admin")
    payload = decode_token(token)
    assert payload["sub"] == "user-1"
    assert payload["role"] == "admin"
    assert payload["exp"] > payload["iat"]
    assert payload["jti"]


def test_jwt_rejects_tampered_token():
    token = create_access_token("user-1", "admin")
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token + "x")


def test_jwt_rejects_expired_token(monkeypatch):
    monkeypatch.setattr(platform_settings, "access_token_minutes", -1)
    token = create_access_token("user-1", "admin")
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token)
