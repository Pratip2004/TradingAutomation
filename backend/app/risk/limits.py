"""Risk limits: editable values (UI / DB `risk_limits`) clamped to env hard caps (§12).

Defaults are the user's numbers (confirmed 2026-12-20): account daily loss ₹5,000, per deployment
₹3,000 with ₹2L capital, 2 lots per order, 8 open positions, kill policy square_off_all.
A deployment's `risk_overrides` can only tighten the account values, never loosen them.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings


class KillPolicy(StrEnum):
    CANCEL_OPEN_ORDERS = "cancel_open_orders"  # cancel working orders; positions stay
    SQUARE_OFF_ALL = "square_off_all"  # cancel, then flatten every strategy position
    FLATTEN_STRATEGY_ONLY = "flatten_strategy_only"  # deployment kills flatten that deployment only


class RiskLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    account_daily_loss: Decimal = Field(Decimal(5000), gt=0)
    deployment_daily_loss: Decimal = Field(Decimal(3000), gt=0)
    deployment_capital: Decimal = Field(Decimal(200000), gt=0)
    max_lots_per_order: int = Field(2, ge=1)
    max_open_positions: int = Field(8, ge=1)  # account: instruments with a net position
    max_open_positions_per_deployment: int = Field(4, ge=1)
    max_open_orders: int = Field(20, ge=1)
    max_open_orders_per_deployment: int = Field(8, ge=1)
    per_trade_risk_pct: Decimal = Field(Decimal(1), gt=0, le=10)  # ceiling for risk_pct sizing
    margin_buffer_pct: Decimal = Field(Decimal(10), ge=0, le=100)
    price_band_pct: Decimal = Field(Decimal(5), gt=0, le=50)  # LIMIT price within ±X% of LTP
    max_consecutive_rejections: int = Field(3, ge=1)
    kill_policy: KillPolicy = KillPolicy.SQUARE_OFF_ALL
    kill_include_manual: bool = False


class HardCaps(BaseModel):
    """Ceilings from env; raising one needs an env edit and a restart."""

    daily_loss: Decimal
    open_positions: int
    lots_per_order: int
    max_ops: int

    @classmethod
    def from_settings(cls, s: Settings) -> HardCaps:
        return cls(
            daily_loss=s.hard_max_daily_loss_inr,
            open_positions=s.hard_max_open_positions,
            lots_per_order=s.hard_max_lots_per_order,
            max_ops=s.global_max_ops,
        )


def clamp(limits: RiskLimits, caps: HardCaps) -> tuple[RiskLimits, list[str]]:
    """`limits` with every value at or below its hard cap; notes say what was clamped."""
    notes: list[str] = []
    data = limits.model_dump()

    def cap(key: str, ceiling: Any) -> None:
        if data[key] > ceiling:
            notes.append(f"{key} {data[key]} clamped to the hard cap {ceiling}")
            data[key] = ceiling

    cap("account_daily_loss", caps.daily_loss)
    cap("deployment_daily_loss", data["account_daily_loss"])
    cap("max_lots_per_order", caps.lots_per_order)
    cap("max_open_positions", caps.open_positions)
    cap("max_open_positions_per_deployment", data["max_open_positions"])
    cap("max_open_orders_per_deployment", data["max_open_orders"])
    return RiskLimits.model_validate(data), notes


class DeploymentLimits(BaseModel):
    """What applies to one deployment: its overrides, never looser than the account limits."""

    model_config = ConfigDict(frozen=True)

    daily_loss: Decimal
    capital: Decimal
    max_lots_per_order: int
    max_open_positions: int
    max_open_orders: int


OVERRIDABLE = {
    "daily_loss": "deployment_daily_loss",
    "capital": "deployment_capital",
    "max_lots_per_order": "max_lots_per_order",
    "max_open_positions": "max_open_positions_per_deployment",
    "max_open_orders": "max_open_orders_per_deployment",
}


def deployment_limits(account: RiskLimits, overrides: dict[str, Any] | None) -> DeploymentLimits:
    o = overrides or {}
    unknown = set(o) - set(OVERRIDABLE)
    if unknown:
        raise ValueError(f"unknown risk overrides: {', '.join(sorted(unknown))}")
    vals: dict[str, Any] = {}
    for key, account_key in OVERRIDABLE.items():
        base = getattr(account, account_key)
        v = o.get(key)
        if v is None:
            vals[key] = base
            continue
        v = type(base)(v) if not isinstance(base, Decimal) else Decimal(str(v))
        if v <= 0:
            raise ValueError(f"risk override {key} must be positive")
        # capital is an allocation, not a limit; everything else can only tighten
        vals[key] = v if key == "capital" else min(v, base)
    return DeploymentLimits(**vals)
