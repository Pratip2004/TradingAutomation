"""/ws/stream relays Redis events to subscribed clients (uses the compose Redis; skips if down)."""

from __future__ import annotations

import json
import threading
import time

import pytest
import redis as redis_sync
from fastapi.testclient import TestClient

from app.config import get_settings


def test_stream_relays_subscribed_topics() -> None:
    url = get_settings().redis_url
    r = redis_sync.Redis.from_url(url)
    try:
        r.ping()
    except redis_sync.ConnectionError:
        pytest.skip("redis unavailable")
    from app.main import create_app

    with TestClient(create_app()) as client, client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"action": "subscribe", "topics": ["tick:NFO:51011", "feed_status"]})
        assert ws.receive_json() == {
            "event": "subscribed",
            "topics": ["feed_status", "tick:NFO:51011"],
        }

        def publish() -> None:
            time.sleep(0.3)
            r.publish("stream:tick", json.dumps({"instrument": "NSE:1", "ltp": "1"}))  # filtered
            r.publish("stream:tick", json.dumps({"instrument": "NFO:51011", "ltp": "110.5"}))
            r.publish("stream:feed_status", json.dumps({"overall": "ok"}))

        threading.Thread(target=publish, daemon=True).start()
        first = ws.receive_json()
        second = ws.receive_json()
    assert first == {"event": "tick", "data": {"instrument": "NFO:51011", "ltp": "110.5"}}
    assert second == {"event": "feed_status", "data": {"overall": "ok"}}
