"""Application settings (pydantic-settings). The only global singleton allowed."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["local", "test", "prod"] = "local"
    live_trading_enabled: bool = False
    log_level: str = "INFO"

    indstocks_base_url: str = "https://api.indstocks.com"
    indstocks_token_url: str = "https://api.indmoney.com/generate/token"  # noqa: S105
    indstocks_ws_prices_url: str = "wss://ws-prices.indstocks.com/api/v1/ws/prices"
    indstocks_ws_orders_url: str = "wss://ws-order-updates.indstocks.com/api/v1/ws/trades"
    indstocks_client_id: SecretStr = SecretStr("")
    indstocks_mpin: SecretStr = SecretStr("")
    indstocks_totp_secret: SecretStr = SecretStr("")
    algo_id_nse: str = "99999"
    algo_id_bse: str = "9999999999999999"
    algo_id_mcx: str = "99999"
    whitelisted_static_ip: str = ""

    database_url: str = "postgresql+asyncpg://indalgo:indalgo@localhost:5433/indalgo"
    redis_url: str = "redis://localhost:6380/0"
    data_dir: Path = Path("./data")
    fernet_key: SecretStr = SecretStr("")

    jwt_secret: SecretStr = SecretStr("")
    admin_username: str = ""
    admin_password_hash: SecretStr = SecretStr("")

    telegram_bot_token: SecretStr = SecretStr("")
    telegram_allowed_chat_ids: str = ""  # comma-separated; the bot ignores every other chat
    # Optional alert categories (critical alerts always go out).
    notify_fills: bool = True
    notify_exits: bool = True
    notify_deployments: bool = True
    notify_reports: bool = True

    @property
    def telegram_chat_ids(self) -> list[int]:
        out: list[int] = []
        for part in self.telegram_allowed_chat_ids.replace(";", ",").split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                out.append(int(part))
        return out

    backtest_engine_url: str = "http://localhost:8000"
    backtest_engine_health_path: str = "/"

    mcp_api_key: SecretStr = SecretStr("")

    hard_max_daily_loss_inr: Decimal = Decimal("10000")
    hard_max_open_positions: int = 10
    hard_max_lots_per_order: int = 10
    global_max_ops: int = Field(default=8, le=9)
    margin_buffer_pct: Decimal = Decimal("10")
    paper_virtual_funds_inr: Decimal = Decimal("500000")  # paper margin checks run against this

    http_timeout_s: float = 10.0

    # market data (Phase 2)
    feed_watchlist: str = ""  # comma-separated, e.g. "NIDX:40000001,MCX:578779"
    feed_stale_seconds: int = 30
    ws_max_connections: int = Field(default=3, ge=1, le=3)
    ws_reserve_connections: int = Field(default=1, ge=0, le=2)
    candle_intervals: str = "3minute,5minute,15minute,60minute"

    @field_validator("backtest_engine_health_path", mode="before")
    @classmethod
    def _strip_comment(cls, v: object) -> object:
        # Allow trailing "# comment" in .env values.
        if isinstance(v, str):
            return v.split("#", 1)[0].strip()
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
