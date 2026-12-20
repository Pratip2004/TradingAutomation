"""Daily instruments master refresh (§6.3)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.broker.indstocks.client import IndstocksClient
from app.core.clock import IST, Clock, SystemClock
from app.core.enums import InstrumentSource
from app.core.logging import get_logger
from app.instruments.parsing import parse_instruments_csv
from app.instruments.repository import InstrumentRepository

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RefreshResult:
    source: InstrumentSource
    rows: int
    raw_path: Path


class InstrumentsService:
    def __init__(
        self,
        client: IndstocksClient,
        repo: InstrumentRepository,
        data_dir: Path,
        clock: Clock | None = None,
    ) -> None:
        self._client = client
        self._repo = repo
        self._data_dir = data_dir
        self._clock = clock or SystemClock()

    async def refresh(
        self, sources: tuple[InstrumentSource, ...] = tuple(InstrumentSource)
    ) -> list[RefreshResult]:
        today = self._clock.now().astimezone(IST).date()
        out_dir = self._data_dir / "instruments" / today.isoformat()
        out_dir.mkdir(parents=True, exist_ok=True)
        results: list[RefreshResult] = []
        for source in sources:
            text = await self._client.get_instruments_csv(source)
            raw_path = out_dir / f"{source.value}.csv"
            raw_path.write_text(text, encoding="utf-8")
            rows = list(parse_instruments_csv(text, source))
            n = await self._repo.replace_source(source, rows, today)
            log.info("instruments_refreshed", source=source.value, rows=n, raw=str(raw_path))
            results.append(RefreshResult(source, n, raw_path))
        return results
