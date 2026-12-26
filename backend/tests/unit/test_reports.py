"""Pre-market ready/blocked and EOD report contents."""

from __future__ import annotations

from datetime import UTC, datetime

from app.broker.indstocks.auth import TokenStatus
from app.scheduler.reports import eod_lines, premarket_lines

TOKEN = TokenStatus(True, True, datetime(2026, 12, 22, 1, 30, tzinfo=UTC), None, 3600, "****abcd")


def test_premarket_ready() -> None:
    ready, lines = premarket_lines(
        token=TOKEN, funds_error=None, feed_overall="idle", kill={"active": False, "scopes": []},
        deployments=[{"status": "RUNNING"}, {"status": "PAUSED"}], live_enabled=False,
    )  # fmt: skip
    assert ready
    assert lines[0] == "✅ Token valid until 22 Dec 07:00"
    assert lines[-1] == "Deployments armed: 1 (paper only)"
    assert "****" not in "\n".join(lines)  # never the token


def test_premarket_blocked_reasons() -> None:
    expired = TokenStatus(True, False, None, None, -5, "")
    ready, lines = premarket_lines(
        token=expired, funds_error="403 TokenException", feed_overall=None,
        kill={"active": True, "reason": "daily loss"}, deployments=[], live_enabled=False,
    )  # fmt: skip
    assert not ready
    text = "\n".join(lines)
    for needle in ("Token missing or expired", "funds) failed", "not running", "daily loss"):
        assert needle in text


def test_eod_lines() -> None:
    state = {
        "pnl": {
            "account": {"net": "-3776.18", "realised": "-3776.18", "unrealised": "0",
                        "charges": "180.2", "open_positions": 0},
            "by_deployment": {"dep_1": {"net": "-3776.18"}},
        },
        "deployments": [{"id": "dep_1", "name": "EMA futures", "trades_today": 2}],
        "kill": {"active": True, "reason": "daily loss"},
    }  # fmt: skip
    lines = eod_lines(state)
    assert lines[0].startswith("Net -₹3,776.18")
    assert "• EMA futures: -₹3,776.18 (2 trade(s))" in lines
    assert lines[-1] == "Kill switch active: daily loss"
