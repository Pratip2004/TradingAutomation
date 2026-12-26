"""Outbox events → notifications: categories, de-duplication, wording, HTML escaping."""

from __future__ import annotations

from app.notify.format import Formatter, inr


def fill(oid: str = "io_1", status: str = "FILLED", reason: str | None = None) -> dict[str, object]:
    return {
        "internal_id": oid, "deployment_id": "dep_ABCDEF123456", "symbol": "NIFTY24DEC24000CE",
        "side": "SELL", "qty": 75, "filled_qty": 75, "avg_price": "110.5", "status": status,
        "purpose": "ENTRY", "mode": "PAPER", "reason": reason,
    }  # fmt: skip


def test_inr_indian_grouping() -> None:
    assert inr("1234567.891") == "₹12,34,567.89"
    assert inr(-3776.18) == "-₹3,776.18"
    assert inr("250", signed=True) == "+₹250.00"
    assert inr("0") == "₹0.00"
    assert inr("n/a") == "n/a"


def test_fill_once_per_order_with_name() -> None:
    f = Formatter({"dep_ABCDEF123456": "NIFTY straddle"})
    n = f("order", fill())
    assert n is not None and n.category == "fill"
    assert n.title == "PAPER fill · SELL 75 NIFTY24DEC24000CE @ ₹110.50"
    assert "NIFTY straddle (123456)" in n.message and n.deployment_id == "dep_ABCDEF123456"
    assert f("order", fill()) is None  # duplicate FILLED event
    assert f("order", fill(status="OPEN")) is None


def test_rejections_broker_vs_risk() -> None:
    f = Formatter()
    broker = f("order", fill(status="REJECTED", reason="RMS: insufficient margin"))
    assert broker is not None and broker.category == "critical" and broker.level == "critical"
    ours = f("order", fill("io_2", status="REJECTED", reason="risk: max open positions"))
    assert ours is not None and ours.category == "info"


def test_kill_and_alert_levels() -> None:
    f = Formatter()
    n = f("kill", {"scope": "account", "activated": True, "policy": "square_off_all",
                   "reason": "daily loss", "cancelled": ["a"], "halted": ["d1", "d2"]})  # fmt: skip
    assert n is not None and n.category == "critical" and "Halted: 2" in n.message
    assert f("kill", {"scope": "account", "activated": False}) is None
    crit = f("alert", {"level": "critical", "message": "Token generation failed"})
    info = f("alert", {"level": "info", "message": "Token generated"})
    assert crit is not None and crit.category == "critical"
    assert info is not None and info.category == "info"


def test_trade_events() -> None:
    f = Formatter()
    hit = f("trade", {"type": "exit_triggered", "deployment_id": "dep_X00001", "name": "Straddle",
                      "reason": "leg_stop", "legs": ["NIFTYCE"], "price": "138.1"})  # fmt: skip
    assert hit is not None and hit.category == "exit" and hit.title.startswith("Leg stop loss hit")
    assert f.names["dep_X00001"] == "Straddle"
    closed = f("trade", {"type": "trade_closed", "deployment_id": "dep_X00001", "trade": 1,
                         "reason": "target", "net": "1250.5", "gross": "1300", "day_realised": "1250.5"})  # fmt: skip
    assert (
        closed is not None and "+₹1,250.50" in closed.title and "combined target" in closed.message
    )
    halted = f(
        "trade", {"type": "phase", "deployment_id": "dep_X00001", "to": "HALTED", "why": "kill"}
    )
    assert halted is not None and halted.category == "critical"
    assert f("trade", {"type": "phase", "deployment_id": "d", "to": "ENTERING"}) is None


def test_deployment_state_and_reports() -> None:
    f = Formatter()
    n = f("deployment_state", {"id": "dep_Q12345", "name": "EMA", "status": "PAUSED",
                               "mode": "PAPER", "phase": "WAITING_ENTRY", "mtm": "-10"})  # fmt: skip
    assert n is not None and n.category == "deployment" and n.title == "EMA (Q12345) paused"
    ok = f("report", {"title": "Pre-market: READY", "lines": ["✅ a"], "level": "info"})
    bad = f("report", {"title": "Pre-market: BLOCKED", "lines": ["❌ b"], "level": "critical"})
    assert ok is not None and ok.category == "report"
    assert bad is not None and bad.category == "critical"


def test_feed_transitions() -> None:
    f = Formatter()
    assert f("feed_status", {"overall": "idle"}) is None
    stale = f("feed_status", {"overall": "stale", "connections": {"c1": {"state": "stale"}}})
    assert stale is not None and stale.category == "critical" and "c1" in stale.message
    assert f("feed_status", {"overall": "stale"}) is None  # no repeat
    rec = f("feed_status", {"overall": "ok"})
    assert rec is not None and rec.title == "Price feed recovered"
    assert f("unknown_kind", {}) is None


def test_html_is_escaped() -> None:
    n = Formatter()("alert", {"level": "error", "message": "<b>x</b> & y"})
    assert n is not None
    assert "&lt;b&gt;x&lt;/b&gt; &amp; y" in n.html() and n.html().startswith("🚨 <b>")
