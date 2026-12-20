"""IndAlgo spec → backtesting-engine spec (engine StrategySpec v1).

The IndAlgo spec is the engine's spec plus extensions, so translation strips the extensions.
backtestability() says whether the engine can run a spec at all, with human-readable reasons.
"""

from __future__ import annotations

from typing import Any

from app.strategy.schema import ENGINE_UNDERLYINGS, StrategySpec, all_legs

INDALGO_TOP_LEVEL = ("exchange", "price_source", "execution", "sizing", "tags")
INDALGO_LEG_FIELDS = ("trail", "reentry")


def backtestability(spec: StrategySpec) -> list[str]:
    """Reasons the engine can't backtest this spec (empty → backtestable)."""
    reasons: list[str] = []
    if spec.underlying not in ENGINE_UNDERLYINGS:
        reasons.append(
            f"The backtest engine supports {' and '.join(ENGINE_UNDERLYINGS)} only "
            f"(not {spec.underlying})."
        )
    if spec.exchange == "MCX":
        reasons.append("The backtest engine has no MCX data.")
    if spec.price_source != "spot":
        reasons.append("The backtest engine prices ATM from the spot index only.")
    for leg in all_legs(spec):
        if leg.trail:
            reasons.append(f"Leg {leg.id}: per-leg trailing stops are IndAlgo-only.")
        if leg.reentry:
            reasons.append(f"Leg {leg.id}: per-leg re-entry is IndAlgo-only.")
    return reasons


def _strip_leg(leg: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in leg.items() if k not in INDALGO_LEG_FIELDS}


def to_engine_spec(spec: StrategySpec) -> dict[str, Any]:
    """Engine JSON. Raises ValueError with the reasons if the spec isn't backtestable."""
    reasons = backtestability(spec)
    if reasons:
        raise ValueError("; ".join(reasons))
    d = spec.model_dump(mode="json")
    for k in INDALGO_TOP_LEVEL:
        d.pop(k, None)
    pos = d["position"]
    for key in ("legs", "bullish", "bearish"):
        if pos.get(key):
            pos[key] = [_strip_leg(leg) for leg in pos[key]]
    return d
