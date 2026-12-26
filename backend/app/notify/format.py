"""Outbox events → user-facing notifications (pure; no I/O).

Categories (critical alerts always go out; the rest follow the NOTIFY_* switches):
  critical   kill, token failure, broker rejection, reconcile mismatch, feed stale, engine errors
  fill       every filled order (entry, exit, square-off, kill)
  exit       SL / target / trailing hits and closed trades with their P&L
  deployment started / paused / halted / stopped / done
  report     pre-market ready/blocked, EOD P&L
  info       token generated, feed recovered and other informational alerts
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

CATEGORIES = ("critical", "fill", "exit", "deployment", "report", "info")

_EXIT_REASONS = {
    "stop": "combined stop loss",
    "target": "combined target",
    "trail": "trailing stop",
    "leg_stop": "leg stop loss",
    "leg_target": "leg target",
    "leg_trail": "leg trailing stop",
    "signal": "exit signal",
    "opposite_signal": "opposite signal",
    "entry_failed": "entry failed",
    "underlying_stop": "underlying stop",
    "spot_move": "underlying move",
    "time": "square-off time",
    "kill": "kill switch",
    "daily_loss": "daily loss limit",
}
_NOTABLE_PHASES = {"DONE", "HALTED", "PAUSED"}
_LEVEL_ICON = {"critical": "🚨", "error": "🚨", "warning": "⚠️", "info": "ℹ️"}


@dataclass(frozen=True, slots=True)
class Notification:
    level: str  # critical | error | warning | info
    category: str
    title: str
    message: str = ""
    deployment_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def html(self) -> str:
        icon = _LEVEL_ICON.get(self.level, "")
        head = f"{icon} <b>{html.escape(self.title)}</b>".strip()
        return head + (f"\n{html.escape(self.message)}" if self.message else "")


def inr(v: Any, *, signed: bool = False) -> str:
    """₹1,23,456.78 (Indian grouping)."""
    try:
        d = Decimal(str(v)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return str(v)
    sign = "-" if d < 0 else ("+" if signed and d > 0 else "")
    whole, frac = f"{abs(d):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join([*groups, tail])
    return f"{sign}₹{whole}.{frac}"


def short_id(dep_id: str | None) -> str:
    return (dep_id or "")[-6:]


class Formatter:
    """Stateful only for de-duplication (one fill message per order, feed transitions)."""

    def __init__(self, names: dict[str, str] | None = None) -> None:
        self.names = names if names is not None else {}  # deployment id → strategy name
        self._filled: dict[str, None] = {}  # insertion-ordered set, capped
        self._feed: str | None = None

    def dep(self, dep_id: str | None) -> str:
        if not dep_id:
            return ""
        name = self.names.get(dep_id)
        return f"{name} ({short_id(dep_id)})" if name else short_id(dep_id)

    def __call__(self, kind: str, p: dict[str, Any]) -> Notification | None:
        fn = getattr(self, f"_{kind}", None)
        return fn(p) if fn else None

    # ------------------------------------------------------------------ kinds

    def _alert(self, p: dict[str, Any]) -> Notification:
        level = str(p.get("level", "info"))
        msg = str(p.get("message", ""))
        critical = level in ("critical", "error")
        title = msg if len(msg) <= 120 else msg[:117] + "…"
        return Notification(
            level, "critical" if critical else "info", title, "" if title == msg else msg
        )

    def _report(self, p: dict[str, Any]) -> Notification:
        lines = [str(x) for x in p.get("lines", [])]
        level = str(p.get("level", "info"))
        category = "critical" if level in ("critical", "error") else "report"
        return Notification(level, category, str(p.get("title", "Report")), "\n".join(lines))

    def _kill(self, p: dict[str, Any]) -> Notification | None:
        if not p.get("activated"):
            return None
        scope = str(p.get("scope", "account"))
        parts = [f"Reason: {p.get('reason') or '—'}", f"Policy: {p.get('policy') or '—'}"]
        for k in ("cancelled", "halted", "paused", "orphan_orders"):
            if p.get(k):
                parts.append(f"{k.replace('_', ' ').capitalize()}: {len(p[k])}")
        if p.get("errors"):
            parts.append("Errors: " + "; ".join(map(str, p["errors"])))
        title = (
            "KILL SWITCH — account" if scope == "account" else f"KILL SWITCH — {self.dep(scope)}"
        )
        return Notification(
            "critical", "critical", title, "\n".join(parts), scope if scope != "account" else None
        )

    def _order(self, p: dict[str, Any]) -> Notification | None:
        status = p.get("status")
        oid = str(p.get("internal_id", ""))
        dep = p.get("deployment_id")
        what = f"{p.get('side', '')} {p.get('filled_qty') or p.get('qty')} {p.get('symbol', '')}"
        mode = str(p.get("mode", "PAPER"))
        if status == "FILLED":
            if oid in self._filled:
                return None
            self._filled[oid] = None
            if len(self._filled) > 5000:
                self._filled.pop(next(iter(self._filled)))
            purpose = str(p.get("purpose", "")).replace("_", " ").lower()
            return Notification(
                "info", "fill", f"{mode} fill · {what} @ {inr(p.get('avg_price'))}",
                f"{purpose.capitalize()} · {self.dep(dep)}", dep, {"order": oid},
            )  # fmt: skip
        if status == "REJECTED":
            reason = str(p.get("reason") or "")
            if reason.startswith("risk:"):  # our own pre-trade refusal: informative, not critical
                return Notification(
                    "warning", "info", f"{mode} order refused · {what}", reason, dep, {"order": oid}
                )
            return Notification(
                "critical",
                "critical",
                f"{mode} order REJECTED · {what}",
                reason or "no reason given",
                dep,
                {"order": oid},
            )
        return None

    def _trade(self, p: dict[str, Any]) -> Notification | None:
        kind = p.get("type")
        dep = p.get("deployment_id")
        name = p.get("name")
        if dep and name:
            self.names.setdefault(str(dep), str(name))
        if kind == "exit_triggered":
            reason = str(p.get("reason", ""))
            label = _EXIT_REASONS.get(reason, reason.replace("_", " "))
            legs = ", ".join(map(str, p.get("legs", [])))
            at = f" at {p['price']}" if p.get("price") else ""
            return Notification(
                "warning" if "stop" in reason else "info",
                "exit",
                f"{label.capitalize()} hit · {self.dep(dep)}",
                f"Exiting {legs}{at}",
                dep,
                p,
            )
        if kind == "trade_closed":
            reason = _EXIT_REASONS.get(str(p.get("reason")), str(p.get("reason")))
            net = inr(p.get("net"), signed=True)
            title = f"Trade {p.get('trade')} closed · {self.dep(dep)} · {net}"
            gross = inr(p.get("gross"), signed=True)
            day = inr(p.get("day_realised"), signed=True)
            msg = f"Exit: {reason} · gross {gross} · day {day}"
            return Notification("info", "exit", title, msg, dep, p)
        if kind == "phase" and p.get("to") in _NOTABLE_PHASES:
            level = "critical" if p["to"] == "HALTED" else "info"
            return Notification(
                level,
                "critical" if level == "critical" else "deployment",
                f"{self.dep(dep)} → {p['to']}",
                str(p.get("why", "")),
                dep,
                p,
            )
        return None

    def _deployment_state(self, p: dict[str, Any]) -> Notification:
        dep = str(p.get("id", ""))
        if p.get("name"):
            self.names[dep] = str(p["name"])
        status = str(p.get("status", ""))
        mtm = inr(p.get("mtm", 0), signed=True)
        msg = f"{p.get('mode', 'PAPER')} · phase {p.get('phase', '—')} · MTM {mtm}"
        if p.get("halt_reason"):
            msg += f"\nHalt reason: {p['halt_reason']}"
        return Notification(
            "warning" if status == "HALTED" else "info",
            "deployment",
            f"{self.dep(dep)} {status.lower()}",
            msg,
            dep,
            {"status": status},
        )

    def _feed_status(self, p: dict[str, Any]) -> Notification | None:
        overall = str(p.get("overall", "")).lower()
        before, self._feed = self._feed, overall
        if overall == before:
            return None
        if overall in ("stale", "disconnected"):
            bad = [
                cid
                for cid, c in (p.get("connections") or {}).items()
                if str(c.get("state", "")).lower() == overall
            ]
            return Notification(
                "critical",
                "critical",
                f"Price feed {overall}",
                f"Connections: {', '.join(bad) or '—'}. Strategies won't enter on stale data.",
            )
        if overall == "ok" and before in ("stale", "disconnected"):
            return Notification("info", "info", "Price feed recovered")
        return None
