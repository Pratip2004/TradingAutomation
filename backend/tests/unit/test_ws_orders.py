from __future__ import annotations

import asyncio
import json
from decimal import Decimal

from websockets.asyncio.server import ServerConnection, serve

from app.broker.indstocks.mappers import map_rest_status, map_ws_status
from app.broker.indstocks.ws_orders import OrderUpdate, OrderUpdateListener, parse_order_update
from app.core.enums import OrderStatus
from app.marketdata.ticks import decode_frame

EXEC = {
    "mode": "order_update",
    "timestamp": 1789628366550,
    "data": {
        "order_id": "97603202",
        "entity_name": "SENSEX 17 SEP 74400 CE",
        "lot": 1,
        "order_type": "BUY",
        "order_status": "S",
        "executed_price": 306.45,
        "elapsed_time": 8,
        "error_message": " ",
        "timestamp": 1789628366544,
        "req_quantity": 20,
        "requested_lot": 1,
    },
}


def test_parse_documented_execution_frame() -> None:
    raw = json.dumps(json.dumps(EXEC))
    u = parse_order_update(decode_frame(raw))
    assert u is not None
    assert u.order_id == "97603202" and u.status is OrderStatus.FILLED
    assert u.executed_price == Decimal("306.45") and u.lot == 1 and u.error_message is None
    assert u.envelope_ts.timestamp() == 1789628366.55
    assert parse_order_update({"mode": "heartbeat"}) is None


def test_status_maps() -> None:
    assert map_ws_status("PF") is OrderStatus.PARTIAL
    assert map_ws_status("PFC") is OrderStatus.CANCELLED
    assert map_ws_status("rj") is OrderStatus.REJECTED
    assert map_ws_status("??") is OrderStatus.UNKNOWN
    assert map_rest_status("PARTIALLY FILLED - EXPIRED") is OrderStatus.EXPIRED
    assert map_rest_status("o-pending") is OrderStatus.OPEN
    assert map_rest_status("SUCCESS") is OrderStatus.FILLED


async def test_listener_subscribes_once_and_parses() -> None:
    got_msgs: list[dict[str, object]] = []

    async def handler(ws: ServerConnection) -> None:
        got_msgs.append(json.loads(await ws.recv()))
        await ws.send(json.dumps(json.dumps(EXEC)))
        await ws.send("heartbeat")
        await ws.wait_closed()

    updates: list[OrderUpdate] = []
    async with serve(handler, "127.0.0.1", 0) as srv:
        port = next(iter(srv.sockets)).getsockname()[1]

        async def provider() -> str:
            return "tok"

        lst = OrderUpdateListener(
            url=f"ws://127.0.0.1:{port}", token_provider=provider, on_update=updates.append
        )
        task = asyncio.create_task(lst.run())
        for _ in range(300):
            if updates:
                break
            await asyncio.sleep(0.01)
        await lst.stop()
        await asyncio.wait_for(task, 3)
    assert got_msgs == [{"action": "subscribe", "mode": "order_update"}]
    assert updates[0].status is OrderStatus.FILLED
