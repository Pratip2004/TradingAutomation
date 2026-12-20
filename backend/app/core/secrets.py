"""Secret masking. Secrets never reach logs, UI or MCP output unmasked."""

from __future__ import annotations

from collections.abc import Iterable

SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "token",
        "access_token",
        "mpin",
        "totp",
        "totp_secret",
        "x-api-key",
        "api_key",
        "password",
        "secret",
        "fernet_key",
        "jwt_secret",
        "bot_token",
    }
)


def mask(value: str | None) -> str:
    """`****last4`; short values are fully masked."""
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"****{value[-4:]}"


def is_sensitive_key(key: str) -> bool:
    k = key.lower()
    return k in SENSITIVE_KEYS or k.endswith(("_token", "_secret", "_key", "password"))


def mask_mapping(data: object) -> object:
    """Recursively mask sensitive keys in dicts/lists."""
    if isinstance(data, dict):
        return {
            k: (
                mask(str(v))
                if isinstance(k, str) and is_sensitive_key(k) and v
                else mask_mapping(v)
            )
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [mask_mapping(v) for v in data]
    return data


class SecretScrubber:
    """Replace known secret values anywhere in a string."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = {s for s in secrets if s and len(s) >= 4}

    def add(self, secret: str) -> None:
        if secret and len(secret) >= 4:
            self._secrets.add(secret)

    def scrub(self, text: str) -> str:
        for s in sorted(self._secrets, key=len, reverse=True):
            if s in text:
                text = text.replace(s, mask(s))
        return text
