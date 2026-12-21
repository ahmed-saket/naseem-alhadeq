"""Password hashing and verification for Naseem Alhadeq."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

PASSWORD_HASH_SCHEME = "pbkdf2_sha256"
PASSWORD_HASH_ITERATIONS = 310_000


def hash_password(password: str) -> str:
    """Create a salted PBKDF2-HMAC-SHA256 hash."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS
    )
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii")
    digest_text = base64.urlsafe_b64encode(digest).decode("ascii")
    return PASSWORD_HASH_SCHEME + "$" + str(PASSWORD_HASH_ITERATIONS) + "$" + salt_text + "$" + digest_text


def verify_password(password: str, stored_hash: str) -> tuple[bool, bool]:
    """Return (is_valid, needs_upgrade); legacy SHA-256 is accepted for migration."""
    if stored_hash.startswith(PASSWORD_HASH_SCHEME + "$"):
        try:
            scheme, iterations_text, salt_text, digest_text = stored_hash.split("$", 3)
            iterations = int(iterations_text)
            if scheme != PASSWORD_HASH_SCHEME or not 100_000 <= iterations <= 2_000_000:
                return False, False
            salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
            expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
            actual = hashlib.pbkdf2_hmac(
                "sha256", password.encode("utf-8"), salt, iterations
            )
            return hmac.compare_digest(actual, expected), False
        except (ValueError, TypeError):
            return False, False

    legacy_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy_hash, stored_hash), True
