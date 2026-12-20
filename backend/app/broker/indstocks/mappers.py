"""Broker status vocabularies → domain OrderStatus (§6.7)."""

from __future__ import annotations

from app.core.enums import OrderStatus

WS_STATUS: dict[str, OrderStatus] = {
    "R": OrderStatus.SUBMITTED,  # Received
    "P": OrderStatus.OPEN,  # Pending at exchange
    "S": OrderStatus.FILLED,  # Success (executed)
    "F": OrderStatus.REJECTED,  # Failed
    "C": OrderStatus.CANCELLED,
    "RJ": OrderStatus.REJECTED,
    "PF": OrderStatus.PARTIAL,
    "PFC": OrderStatus.CANCELLED,  # partially filled, remainder cancelled
}

REST_STATUS: dict[str, OrderStatus] = {
    "QUEUED": OrderStatus.SUBMITTED,
    "INITIATED": OrderStatus.SUBMITTED,
    "PROCESSING": OrderStatus.SUBMITTED,
    "O-PENDING": OrderStatus.OPEN,
    "SL-PENDING": OrderStatus.OPEN,
    "PENDING": OrderStatus.OPEN,
    "MODIFIED": OrderStatus.OPEN,
    "PARTIALLY FILLED": OrderStatus.PARTIAL,
    "SUCCESS": OrderStatus.FILLED,
    "CANCELLED": OrderStatus.CANCELLED,
    "PARTIALLY FILLED - CANCELLED": OrderStatus.CANCELLED,
    "ABORTED": OrderStatus.REJECTED,
    "FAILED": OrderStatus.REJECTED,
    "REJECTED": OrderStatus.REJECTED,
    "EXPIRED": OrderStatus.EXPIRED,
    "PARTIALLY FILLED - EXPIRED": OrderStatus.EXPIRED,
}


def map_ws_status(code: str) -> OrderStatus:
    return WS_STATUS.get(code.strip().upper(), OrderStatus.UNKNOWN)


def map_rest_status(status: str) -> OrderStatus:
    return REST_STATUS.get(" ".join(status.strip().upper().split()), OrderStatus.UNKNOWN)
