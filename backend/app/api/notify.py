"""/api/alerts and /api/notify: stored alert history, notifier/Telegram/MCP status, test message."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.api.deps import State, User
from app.notify.outbox import NOTIFIER_HEARTBEAT_KEY, NOTIFY_QUEUE, Outbox
from app.notify.store import AlertStore

router = APIRouter(prefix="/api", tags=["notify"])


class AlertOut(BaseModel):
    id: int
    at: datetime
    level: str
    category: str
    title: str
    message: str
    deployment_id: str | None
    sent_at: datetime | None
    send_error: str | None


class NotifyStatus(BaseModel):
    notifier_up: bool
    telegram_active: bool  # the running notifier has a bot
    telegram_configured: bool  # token + chat ids in env (secrets never returned)
    chat_count: int
    queue_length: int
    categories: dict[str, bool]
    mcp_enabled: bool
    mcp_path: str = "/mcp/"


@router.get("/alerts")
async def alerts(
    st: State,
    _u: User,
    limit: int = Query(200, le=1000),
    category: str | None = None,
    before_id: int | None = None,
) -> list[AlertOut]:
    rows = await AlertStore(st.sessions).recent(limit, category=category, before_id=before_id)
    return [AlertOut.model_validate(r, from_attributes=True) for r in rows]


@router.get("/notify/status")
async def notify_status(st: State, _u: User) -> NotifyStatus:
    s = st.settings
    hb = await st.redis.get(NOTIFIER_HEARTBEAT_KEY)
    return NotifyStatus(
        notifier_up=hb is not None,
        telegram_active=hb == "telegram",
        telegram_configured=bool(s.telegram_bot_token.get_secret_value() and s.telegram_chat_ids),
        chat_count=len(s.telegram_chat_ids),
        queue_length=int(await st.redis.llen(NOTIFY_QUEUE)),
        categories={
            "critical": True,
            "fill": s.notify_fills,
            "exit": s.notify_exits,
            "deployment": s.notify_deployments,
            "report": s.notify_reports,
        },
        mcp_enabled=bool(s.mcp_api_key.get_secret_value()),
    )


@router.post("/notify/test")
async def notify_test(st: State, _u: User) -> dict[str, bool]:
    """Queue an info alert: it lands in the alerts table and, with Telegram set up, your chat."""
    await Outbox(st.redis, st.clock).alert("info", "Test message from the IndAlgo dashboard ✅")
    return {"queued": True}
