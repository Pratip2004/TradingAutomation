"""CLAUDE.md rule 4: no code path may call BrokerAdapter order writes except oms.OrderManager."""

from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).parents[2] / "app"
WRITE_CALL = re.compile(r"\.(place_order|modify_order|cancel_order)\(")


def test_only_the_oms_calls_order_writes() -> None:
    offenders = [
        f"{p.relative_to(APP)}:{n}"
        for p in APP.rglob("*.py")
        if p.relative_to(APP).as_posix() != "oms/manager.py"
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if WRITE_CALL.search(line)
    ]
    assert offenders == []
