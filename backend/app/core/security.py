import base64
import json
import os
import time
from typing import Any

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings
from app.core.exceptions import AuthException

# Argon2id password hasher with ASVS L2 recommended parameters
pwd_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,  # 64 MB
    parallelism=4,
    hash_len=32,
    salt_len=16,
)


def hash_password(password: str) -> str:
    """Hash password using Argon2id."""
    return pwd_hasher.hash(password)


def _normalize_argon2_hash(h: str) -> str:
    """Normalize Argon2 parameter order to canonical RFC 9106 order (m, t, p)."""
    if not h or not h.startswith("$argon2"):
        return h
    parts = h.split("$")
    if len(parts) >= 6 and "," in parts[3]:
        params = dict(kv.split("=") for kv in parts[3].split(",") if "=" in kv)
        if "m" in params and "t" in params and "p" in params:
            ordered_params = f"m={params['m']},t={params['t']},p={params['p']}"
            return f"${parts[1]}${parts[2]}${ordered_params}${parts[4]}${parts[5]}"
    return h


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify exact password against Argon2id hash."""
    if not plain_password or not hashed_password:
        return False
    try:
        normalized = _normalize_argon2_hash(hashed_password)
        return pwd_hasher.verify(normalized, plain_password)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def _get_totp_keyring() -> dict[str, bytes]:
    """Returns map of key_id -> 32-byte AES-256-GCM key."""
    keyring: dict[str, bytes] = {
        settings.TOTP_KEY_ID: base64.b64decode(settings.TOTP_ENCRYPTION_KEY, validate=True)
    }
    try:
        prev = json.loads(settings.TOTP_PREVIOUS_KEYS_JSON or "{}")
        if isinstance(prev, dict):
            for kid, b64_key in prev.items():
                raw = base64.b64decode(b64_key, validate=True)
                if len(raw) == 32:
                    keyring[str(kid)] = raw
    except Exception:
        pass
    return keyring


def encrypt_totp_secret(plaintext_secret: str, key_id: str | None = None) -> str:
    """Encrypt TOTP secret using AES-256-GCM in versioned format (key_id:iv:tag:ct)."""
    active_kid = key_id or settings.TOTP_KEY_ID
    keyring = _get_totp_keyring()
    key = keyring.get(active_kid)
    if not key:
        raise AuthException(f"Unknown TOTP encryption key_id: {active_kid}", code="TOTP_KEY_UNKNOWN")
    aesgcm = AESGCM(key)
    iv = os.urandom(12)
    ciphertext_and_tag = aesgcm.encrypt(iv, plaintext_secret.encode("utf-8"), active_kid.encode("utf-8"))
    ct = ciphertext_and_tag[:-16]
    tag = ciphertext_and_tag[-16:]
    return f"{active_kid}:{iv.hex()}:{tag.hex()}:{ct.hex()}"


def decrypt_totp_secret(encrypted_secret: str) -> str:
    """Decrypt TOTP secret using AES-256-GCM with key_id rotation support."""
    try:
        keyring = _get_totp_keyring()
        parts = encrypted_secret.split(":")
        if len(parts) == 4:
            kid, iv_hex, tag_hex, ct_hex = parts
            key = keyring.get(kid)
            if not key:
                raise AuthException(f"Missing TOTP decryption key for key_id={kid}", code="TOTP_KEY_MISSING")
            aesgcm = AESGCM(key)
            decrypted = aesgcm.decrypt(
                bytes.fromhex(iv_hex),
                bytes.fromhex(ct_hex) + bytes.fromhex(tag_hex),
                kid.encode("utf-8"),
            )
            return decrypted.decode("utf-8")
        if len(parts) == 3:
            iv_hex, tag_hex, ct_hex = parts
            key = keyring[settings.TOTP_KEY_ID]
            aesgcm = AESGCM(key)
            decrypted = aesgcm.decrypt(
                bytes.fromhex(iv_hex),
                bytes.fromhex(ct_hex) + bytes.fromhex(tag_hex),
                None,
            )
            return decrypted.decode("utf-8")
        raise AuthException("Unsupported TOTP ciphertext format.", code="TOTP_DECRYPTION_FAILED")
    except AuthException:
        raise
    except Exception as e:
        raise AuthException(f"Failed to decrypt TOTP secret: {e!s}", code="TOTP_DECRYPTION_FAILED")


def verify_totp_and_get_step(
    secret: str, code: str, last_used_step: int | None = None, window: int = 1
) -> int | None:
    """Verifies a 6-digit TOTP code and blocks replay of the same or earlier time-step."""
    clean_code = code.strip()
    if not clean_code.isdigit():
        return None
    totp = pyotp.TOTP(secret)
    current_step = int(time.time()) // totp.interval
    for offset in range(-window, window + 1):
        candidate_step = current_step + offset
        expected = totp.at(candidate_step * totp.interval)
        if pyotp.utils.strings_equal(clean_code, expected):
            if last_used_step is not None and candidate_step <= last_used_step:
                return None
            return candidate_step
    return None


def verify_totp_code(secret: str, code: str, window: int = 1) -> bool:
    """Verifies a 6-digit TOTP code against the secret with standard RFC 6238 drift window."""
    return verify_totp_and_get_step(secret, code, last_used_step=None, window=window) is not None


def _issue_jwt(
    user_id: str,
    tenant_id: str,
    email: str,
    role: str,
    typ: str,
    expires_delta_seconds: int,
) -> str:
    now = int(time.time())
    payload = {
        "jti": os.urandom(16).hex(),
        "typ": typ,
        "sub": user_id,
        "tenant_id": tenant_id,
        "email": email,
        "role": role,
        "iat": now,
        "exp": now + expires_delta_seconds,
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


def create_session_jwt(
    user_id: str,
    tenant_id: str,
    email: str,
    role: str,
    expires_delta_seconds: int | None = None,
    typ: str = "session",
) -> str:
    """Creates a signed HMAC-SHA256 JWT containing authenticated user context."""
    ttl = expires_delta_seconds if expires_delta_seconds is not None else settings.SESSION_TTL_SECONDS
    return _issue_jwt(
        user_id=user_id,
        tenant_id=tenant_id,
        email=email,
        role=role,
        typ=typ,
        expires_delta_seconds=ttl,
    )


def create_2fa_challenge_jwt(
    user_id: str,
    tenant_id: str,
    email: str,
    role: str,
    expires_delta_seconds: int = 300,
) -> str:
    """Creates a short-lived 2FA challenge JWT (typ='2fa_challenge')."""
    return _issue_jwt(
        user_id=user_id,
        tenant_id=tenant_id,
        email=email,
        role=role,
        typ="2fa_challenge",
        expires_delta_seconds=expires_delta_seconds,
    )


def verify_session_jwt(token: str, expected_typ: str = "session") -> dict[str, Any]:
    """Verifies a 3-part HS256 JWT and enforces required claims and token type."""
    if not token or len(token.split(".")) != 3:
        raise AuthException("Invalid session token format.", code="INVALID_TOKEN")

    try:
        claims = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=["HS256"],
            options={"require": ["exp", "iat", "sub", "tenant_id", "jti", "typ"]},
        )
    except jwt.ExpiredSignatureError:
        raise AuthException("Session token has expired.", code="TOKEN_EXPIRED")
    except jwt.InvalidTokenError as e:
        raise AuthException(f"Invalid session token: {e!s}", code="INVALID_TOKEN")

    if claims.get("typ") != expected_typ:
        raise AuthException(
            f"Invalid token type '{claims.get('typ')}'; expected '{expected_typ}'.",
            code="INVALID_TOKEN_TYPE",
        )

    return claims
