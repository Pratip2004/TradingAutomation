"""Internal identifiers."""

from __future__ import annotations

from ulid import ULID


def new_id(prefix: str) -> str:
    return f"{prefix}_{ULID()}"


def internal_order_id() -> str:
    return new_id("io")
