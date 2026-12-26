"""Telegram command logic, independent of the Telegram library: text in → HTML text out.

/kill and /squareoff only arm a one-time code; `/confirm <code>` from the same chat within
CONFIRM_TTL executes it. Nothing here can go live or place an order directly.
"""

from __future__ import annotations

import html
import json
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app import control
from app.api.deps import ApiState
from app.control import ControlError
from app.core.clock import IST
from app.marketdata.tickbus import REDIS_FEED_STATUS_KEY
from app.notify.format import inr, short_id

CONFIRM_TTL = timedelta(seconds=60)

HELP = """<b>IndAlgo commands</b>
/status: worker, kill, P&amp;L, token, feed
/pnl: today's P&amp;L by deployment
/positions: open positions
/orders: today's orders (open first)
/deployments: deployments with ids
/pause &lt;id&gt; · /resume &lt;id&gt;
/kill [all|&lt;id&gt;]: needs /confirm
/squareoff &lt;id&gt;: flatten and stop; needs /confirm
/confirm &lt;code&gt;
/token: token expiry
Ids can be any unique part of a deployment id."""


@dataclass
class _Pending:
    action: str
    arg: str
    chat_id: int
    expires: datetime
    summary: str


def e(v: Any) -> str:
    return html.escape(str(v))


def _hm(dt: str | datetime | None) -> str:
    if not dt:
        return "—"
    try:
        d = datetime.fromisoformat(dt) if isinstance(dt, str) else dt
    except ValueError:
        return str(dt)
    return d.astimezone(IST).strftime("%H:%M:%S")


class BotCommands:
    def __init__(self, st: ApiState) -> None:
        self.st = st
        self.pending: dict[str, _Pending] = {}
        self._table: dict[str, Callable[[int, str], Awaitable[str]]] = {
            "start": self.help,
            "help": self.help,
            "status": self.status,
            "pnl": self.pnl,
            "positions": self.positions,
            "orders": self.orders,
            "deployments": self.deployments,
            "pause": self.pause,
            "resume": self.resume,
            "kill": self.kill,
            "squareoff": self.squareoff,
            "confirm": self.confirm,
            "token": self.token,
        }

    async def handle(self, chat_id: int, text: str) -> str:
        parts = text.strip().split(maxsplit=1)
        if not parts or not parts[0].startswith("/"):
            return "Send /help for the commands."
        cmd = parts[0][1:].split("@", 1)[0].lower()  # /status@IndAlgoBot
        arg = parts[1].strip() if len(parts) > 1 else ""
        fn = self._table.get(cmd)
        if fn is None:
            return f"Unknown command /{e(cmd)}. Send /help."
        try:
            return await fn(chat_id, arg)
        except ControlError as err:
            return f"⚠️ {e(err)}"

    # ------------------------------------------------------------------ reads

    async def help(self, _c: int, _a: str) -> str:
        return HELP

    async def status(self, _c: int, _a: str) -> str:
        hb = await self.st.commands.heartbeat()
        s = await control.engine_state(self.st)
        lines = ["<b>IndAlgo status</b>", f"Worker: {'running · ' + _hm(hb) if hb else '❌ DOWN'}"]
        if s:
            k = s.get("kill") or {}
            lines.append(f"Mode: {e(s.get('mode', 'PAPER'))}")
            if k.get("active"):
                lines.append(
                    f"🚨 Kill ACTIVE since {_hm(k.get('since'))}: {e(k.get('reason') or '')}"
                )
            elif k.get("scopes"):
                lines.append(f"Kill active for: {e(', '.join(k['scopes']))}")
            else:
                lines.append("Kill: off")
            a = (s.get("pnl") or {}).get("account") or {}
            lines.append(
                f"Day P&amp;L: <b>{inr(a.get('net', 0), signed=True)}</b> "
                f"(realised {inr(a.get('realised', 0), signed=True)}, "
                f"open {inr(a.get('unrealised', 0), signed=True)})"
            )
            deps = s.get("deployments") or []
            by: dict[str, int] = {}
            for d in deps:
                by[d.get("status", "?")] = by.get(d.get("status", "?"), 0) + 1
            summary = ", ".join(f"{n} {k.lower()}" for k, n in sorted(by.items())) or "none"
            lines.append(f"Deployments: {e(summary)}")
            lines.append(f"Open positions: {len(s.get('positions') or [])}")
        lines.append(await self._token_line())
        feed = await self.st.redis.get(REDIS_FEED_STATUS_KEY)
        if feed:
            lines.append(f"Feed: {e(json.loads(feed).get('overall', '—'))}")
        return "\n".join(lines)

    async def pnl(self, _c: int, _a: str) -> str:
        s = await self._state()
        p = s.get("pnl") or {}
        a = p.get("account") or {}
        names = {d["id"]: d.get("name", "") for d in s.get("deployments") or []}
        lines = [
            f"<b>Day P&amp;L {e(s.get('day', ''))}</b>",
            f"Net <b>{inr(a.get('net', 0), signed=True)}</b> · realised "
            f"{inr(a.get('realised', 0), signed=True)} · open "
            f"{inr(a.get('unrealised', 0), signed=True)} · charges {inr(a.get('charges', 0))}",
        ]
        for dep, b in (p.get("by_deployment") or {}).items():
            lines.append(
                f"• {e(names.get(dep) or '')} <code>{e(short_id(dep))}</code>: "
                f"{inr(b.get('net', 0), signed=True)}"
            )
        return "\n".join(lines)

    async def positions(self, _c: int, _a: str) -> str:
        s = await self._state()
        rows = s.get("positions") or []
        if not rows:
            return "No open positions."
        lines = ["<b>Open positions</b>"]
        for r in rows:
            lines.append(
                f"• {e(r.get('symbol'))} {int(r.get('net_qty', 0)):+d} @ {inr(r.get('avg'))} · "
                f"LTP {inr(r.get('ltp')) if r.get('ltp') else '—'} · "
                f"{inr(r.get('unrealised', 0), signed=True)} "
                f"<code>{e(short_id(r.get('deployment_id')))}</code>"
            )
        return "\n".join(lines)

    async def orders(self, _c: int, _a: str) -> str:
        today = self.st.clock.now().astimezone(IST).date()
        rows = await control.orders(self.st, today, limit=30)
        if not rows:
            return "No orders today."
        rows.sort(key=lambda r: (r.status not in control.OPEN_STATUSES, -r.created_at.timestamp()))
        lines = [f"<b>Orders today</b> ({len(rows)} shown)"]
        for r in rows:
            sym = r.contract.get("trading_symbol") or r.security_id
            px = r.avg_price if r.avg_price is not None else r.price
            lines.append(
                f"• {_hm(r.created_at)} {e(r.side)} {r.qty} {e(sym)} {e(r.status)}"
                f"{' @ ' + inr(px) if px is not None else ''} · {e(r.purpose)}"
            )
        return "\n".join(lines)

    async def deployments(self, _c: int, _a: str) -> str:
        s = await control.engine_state(self.st)
        live = {d["id"]: d for d in (s or {}).get("deployments") or []}
        deps = await self.st.strategies.deployments()
        if not deps:
            return "No deployments."
        names = {x.id: x.name for x in await self.st.strategies.list_strategies()}
        lines = ["<b>Deployments</b>"]
        for d in reversed(deps[-15:]):
            lv = live.get(d.id) or {}
            extra = f" · {e(lv['phase'])} · MTM {inr(lv.get('mtm', 0), signed=True)}" if lv else ""
            lines.append(
                f"• <code>{e(short_id(d.id))}</code> {e(names.get(d.strategy_id, '?'))} "
                f"v{d.strategy_version} · {e(d.mode.value)} · {e(d.status.value)}{extra}"
            )
        return "\n".join(lines)

    async def token(self, _c: int, _a: str) -> str:
        return await self._token_line()

    # ------------------------------------------------------------------ writes

    async def pause(self, _c: int, arg: str) -> str:
        d = await control.deployment_action(self.st, arg, "pause")
        return (
            f"⏸ Paused <code>{e(short_id(d.id))}</code>. Open positions are kept; no new entries."
        )

    async def resume(self, _c: int, arg: str) -> str:
        d = await control.deployment_action(self.st, arg, "resume")
        return f"▶️ Resumed <code>{e(short_id(d.id))}</code>."

    async def kill(self, chat_id: int, arg: str) -> str:
        target = arg.strip().lower() or "all"
        if target in ("all", "account"):
            return self._arm(
                chat_id, "kill", "account", "KILL ALL: block entries, cancel orders, square off"
            )
        d = await control.find_deployment(self.st, arg)
        return self._arm(chat_id, "kill", d.id, f"KILL deployment {short_id(d.id)}")

    async def squareoff(self, chat_id: int, arg: str) -> str:
        d = await control.find_deployment(self.st, arg)
        return self._arm(chat_id, "squareoff", d.id, f"SQUARE OFF and stop {short_id(d.id)}")

    async def confirm(self, chat_id: int, arg: str) -> str:
        self._expire()
        p = self.pending.pop(arg.strip().upper(), None)
        if p is None or p.chat_id != chat_id:
            return "⚠️ No pending action with that code (codes expire after 60 s)."
        if p.action == "kill":
            out = await control.kill(self.st, "manual kill from Telegram", scope=p.arg)
            if out.queued:
                return (
                    "🚨 Kill stored — the worker is DOWN; it will start killed. Check the broker."
                )
            return f"🚨 Kill switch triggered ({e(p.arg)})."
        if p.action == "squareoff":
            await control.deployment_action(self.st, p.arg, "stop")
            return f"🛑 Squaring off and stopping <code>{e(short_id(p.arg))}</code>."
        return "⚠️ Unknown action."

    # ------------------------------------------------------------------ helpers

    def _arm(self, chat_id: int, action: str, arg: str, summary: str) -> str:
        self._expire()
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        self.pending[code] = _Pending(
            action, arg, chat_id, self.st.clock.now() + CONFIRM_TTL, summary
        )
        return f"⚠️ {e(summary)}\nSend <code>/confirm {code}</code> within 60 s."

    def _expire(self) -> None:
        now = self.st.clock.now()
        for k in [k for k, p in self.pending.items() if p.expires <= now]:
            del self.pending[k]

    async def _state(self) -> dict[str, Any]:
        s = await control.engine_state(self.st)
        if s is None:
            raise ControlError("the trading worker isn't running")
        return s

    async def _token_line(self) -> str:
        if self.st.tokens is None:
            return "Token: unknown"
        t = await self.st.tokens.status()
        if not t.has_token:
            return "Token: ❌ missing"
        if not t.valid:
            return "Token: ❌ expired"
        left = t.seconds_left or 0
        return f"Token: valid until {_hm(t.expires_at)} (in {left // 3600}h {left % 3600 // 60}m)"
