from __future__ import annotations

import json

import pytest

from app.broker.indstocks.errors import (
    DataError,
    InvalidMpinError,
    InvalidTotpError,
    RateLimitError,
    ServerError,
    TokenError,
    TokenGenerationError,
    TokenThrottledError,
    ValidationError,
    parse_error,
    parse_token_generation_error,
)


def j(d: object) -> bytes:
    return json.dumps(d).encode()


@pytest.mark.parametrize(
    ("status", "body", "cls"),
    [
        (
            403,
            {"status": "error", "message": "expired", "error_type": "TokenException"},
            TokenError,
        ),
        (401, {"status": "error", "message": "nope", "error_type": "TokenException"}, TokenError),
        (
            400,
            {"status": "error", "message": "margin", "error_type": "RequestValidationException"},
            ValidationError,
        ),
        (
            400,
            {"status": "error", "message": "bad", "error_type": "InvalidRequestException"},
            ValidationError,
        ),
        (400, {"status": "error", "message": "x", "error_type": "DataException"}, DataError),
        (429, {"error": "Rate limit exceeded", "success": False}, RateLimitError),
        (
            429,
            {"status": "error", "message": "slow", "error_type": "TooManyRequestsException"},
            RateLimitError,
        ),
        (
            512,
            {
                "status": "error",
                "message": "lookup failed",
                "error_type": "InternalServerException",
            },
            ServerError,
        ),
        (
            500,
            {"message": "Something went wrong. Please try again later.", "success": False},
            ServerError,
        ),
        (
            400,
            {"message": "Bad Request", "debug_info": "Invalid exchange, segment"},
            ValidationError,
        ),
        (499, {"status": "Failure", "message": "invalid json"}, ValidationError),
    ],
)
def test_parse_error_shapes(status: int, body: dict[str, object], cls: type[Exception]) -> None:
    err = parse_error(status, j(body))
    assert type(err) is cls
    assert err.http_status == status


def test_option_chain_message_includes_debug_info() -> None:
    err = parse_error(400, j({"message": "Bad Request", "debug_info": "Invalid expiry"}))
    assert "Invalid expiry" in err.message


def test_512_with_order_id_means_saved() -> None:
    err = parse_error(
        512,
        j(
            {
                "status": "error",
                "message": "timeout",
                "error_type": "InternalServerException",
                "data": {"order_id": "DRV-123"},
            }
        ),
    )
    assert isinstance(err, ServerError)
    assert err.order_id == "DRV-123"


def test_non_json_body() -> None:
    err = parse_error(502, b"<html>bad gateway</html>")
    assert isinstance(err, ServerError)


@pytest.mark.parametrize(
    ("status", "msg", "cls"),
    [
        (400, "Invalid TOTP code.", InvalidTotpError),
        (400, "Invalid PIN.", InvalidMpinError),
        (400, "Please wait a minute before requesting another token.", TokenThrottledError),
        (403, "Invalid client or TOTP not enabled.", TokenGenerationError),
    ],
)
def test_token_generation_errors(status: int, msg: str, cls: type[Exception]) -> None:
    err = parse_token_generation_error(status, j({"message": msg}))
    assert type(err) is cls
