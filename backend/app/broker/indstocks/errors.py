"""Typed INDstocks error hierarchy and parsing of all documented error shapes.

Shapes seen in the docs (verified 2026-12-20, docs dated 2026-12-15):
- standard:      {"status": "error", "message": "...", "error_type": "RequestValidationException"}
- market/*:      {"message": "...", "success": false}
- chain/contract:{"message": "Bad Request", "debug_info": "..."}
- 429 market/*:  {"error": "Rate limit exceeded", "success": false}
- token gen:     {"message": "..."}
- /margin bad JSON: HTTP 499 {"status": "Failure", ...}
Always branch on HTTP status first, then error_type.
"""

from __future__ import annotations

import json
from typing import Any


class IndstocksError(Exception):
    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        error_type: str | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.http_status = http_status
        self.error_type = error_type
        self.payload = payload

    def __str__(self) -> str:
        parts = [self.message]
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        if self.error_type:
            parts.append(f"type={self.error_type}")
        return " ".join(parts)


class TokenError(IndstocksError):
    """TokenException: 403 (sometimes 401). Token expired, replaced or revoked."""


class ValidationError(IndstocksError):
    """RequestValidationException / InvalidRequestException (400, 499), incl. RMS rejections."""


class DataError(IndstocksError):
    """DataException: bad/unknown instrument, or no data."""


class RateLimitError(IndstocksError):
    """TooManyRequestsException / 429."""


class ServerError(IndstocksError):
    """5xx or InternalServerException (512). A 512 carrying `order_id` means the order WAS saved."""

    def __init__(self, message: str, *, order_id: str | None = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.order_id = order_id


class TokenGenerationError(IndstocksError):
    """Failure of POST /generate/token."""


class InvalidTotpError(TokenGenerationError):
    pass


class InvalidMpinError(TokenGenerationError):
    pass


class TokenThrottledError(TokenGenerationError):
    """Local or remote 1-generation-per-minute guard, or lockout protection."""


class TransportError(IndstocksError):
    """Network failure / timeout: outcome unknown."""


def _decode(body: bytes | str) -> Any:
    try:
        return json.loads(body)
    except (ValueError, TypeError):
        return None


def _extract_message(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        for key in ("message", "error", "debug_info"):
            v = payload.get(key)
            if isinstance(v, str) and v:
                dbg = payload.get("debug_info")
                if key == "message" and isinstance(dbg, str) and dbg and dbg != v:
                    return f"{v}: {dbg}"
                return v
            if isinstance(v, dict) and isinstance(v.get("message"), str):
                return str(v["message"])
    return fallback


def _extract_order_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for container in (payload, payload.get("data")):
        if isinstance(container, dict):
            oid = container.get("order_id")
            if isinstance(oid, str) and oid:
                return oid
    return None


def parse_error(http_status: int, body: bytes | str) -> IndstocksError:
    payload = _decode(body)
    error_type: str | None = None
    if isinstance(payload, dict):
        et = payload.get("error_type") or payload.get("error_code")
        if isinstance(et, str):
            error_type = et
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    msg = _extract_message(payload, text[:200] or f"HTTP {http_status}")
    kw: dict[str, Any] = {"http_status": http_status, "error_type": error_type, "payload": payload}

    if error_type == "TokenException" or http_status in (401, 403):
        return TokenError(msg, **kw)
    if error_type in ("TooManyRequestsException", "RateLimitException") or http_status == 429:
        return RateLimitError(msg, **kw)
    if error_type == "InternalServerException" or http_status == 512 or http_status >= 500:
        return ServerError(msg, order_id=_extract_order_id(payload), **kw)
    if error_type == "DataException":
        return DataError(msg, **kw)
    if http_status in (400, 404, 422, 499) or error_type in (
        "RequestValidationException",
        "InvalidRequestException",
    ):
        return ValidationError(msg, **kw)
    return IndstocksError(msg, **kw)


def parse_token_generation_error(http_status: int, body: bytes | str) -> TokenGenerationError:
    payload = _decode(body)
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    msg = _extract_message(payload, text[:200] or f"HTTP {http_status}")
    low = msg.lower()
    kw: dict[str, Any] = {"http_status": http_status, "payload": payload}
    if "totp" in low and "invalid" in low and "client" not in low:
        return InvalidTotpError(msg, **kw)
    if "pin" in low and "invalid" in low:
        return InvalidMpinError(msg, **kw)
    if http_status == 429 or "wait a minute" in low:
        return TokenThrottledError(msg, **kw)
    return TokenGenerationError(msg, **kw)
