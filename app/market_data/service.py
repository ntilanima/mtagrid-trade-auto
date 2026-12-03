"""Market-data orchestration: fetch, validate, store, serve."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy.orm import Session

from app.config import Settings, settings
from app.market_data.base import DataSourceConflict, MarketDataProvider, ProviderError
from app.market_data.factory import build_provider
from app.market_data.instruments import normalise_symbol, normalise_timeframe, timeframe_minutes
from app.market_data.quality import normalise_candles, quality_report
from app.market_data.storage import latest_candle_time, load_candles, upsert_candles
from app.observability import metrics
from app.observability.notifications import notify

logger = logging.getLogger(__name__)


class MarketDataError(RuntimeError):
    """Raised when no usable candles can be served."""


@dataclass
class MarketDataBundle:
    frame: pd.DataFrame
    source: str
    is_synthetic: bool
    quality: dict
    synced: bool
    provider: str
    warnings: list[str] = field(default_factory=list)

    @property
    def symbol(self) -> str:
        return str(self.frame["symbol"].iloc[0])

    @property
    def timeframe(self) -> str:
        return str(self.frame["timeframe"].iloc[0])

    def meta(self) -> dict:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "rows": int(len(self.frame)),
            "source": self.source,
            "is_synthetic": self.is_synthetic,
            "provider": self.provider,
            "synced": self.synced,
            "warnings": self.warnings,
            "quality": self.quality,
        }


class MarketDataService:
    """Application-facing data access with on-demand incremental sync."""

    def __init__(
        self,
        session: Session,
        config: Settings | None = None,
        provider: MarketDataProvider | None = None,
    ) -> None:
        self.session = session
        self.config = config or settings
        self.provider = provider or build_provider(self.config)

    def sync(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
    ) -> tuple[int, int, dict]:
        symbol = normalise_symbol(symbol)
        timeframe = normalise_timeframe(timeframe)
        raw = self.provider.fetch_candles(symbol, timeframe, limit=limit, end=end)
        source = str(raw["source"].iloc[0]) if "source" in raw.columns else self.provider.name
        frame = normalise_candles(raw, symbol, timeframe, source=source)
        stats = upsert_candles(self.session, frame, symbol, timeframe, source)
        self.session.commit()
        return stats["inserted"], stats["updated"], quality_report(frame, timeframe)

    def get_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        end: datetime | None = None,
        auto_sync: bool = True,
    ) -> MarketDataBundle:
        symbol = normalise_symbol(symbol)
        timeframe = normalise_timeframe(timeframe)
        warnings: list[str] = []
        synced = False

        stored = load_candles(self.session, symbol, timeframe, limit=limit)
        if auto_sync and self._needs_sync(stored, timeframe, limit):
            try:
                self.sync(symbol, timeframe, limit=limit, end=end)
                synced = True
            except (ProviderError, DataSourceConflict, ValueError) as exc:
                message = f"Market data sync skipped: {exc}"
                warnings.append(message)
                logger.warning(message, extra={"symbol": symbol, "timeframe": timeframe})
                metrics.increment("market_data_failures")
                # Never silently substitute another source: the caller keeps the
                # last stored bars, the warning travels with the response, and
                # the failure is reported out of band.
                notify(
                    "market_data_failure",
                    "Market-data sync failed; stored candles are served unchanged.",
                    symbol=symbol,
                    timeframe=timeframe,
                )
            stored = load_candles(self.session, symbol, timeframe, limit=limit)

        if stored.empty:
            raise MarketDataError(
                f"No candles available for {symbol} {timeframe}: {warnings[-1] if warnings else 'provider returned no data'}"
            )

        source = str(stored["source"].iloc[0])
        return MarketDataBundle(
            frame=stored,
            source=source,
            is_synthetic="synthetic" in source.lower() or "mock" in source.lower(),
            quality=quality_report(stored, timeframe),
            synced=synced,
            provider=self.provider.name,
            warnings=warnings,
        )

    def _needs_sync(self, stored: pd.DataFrame, timeframe: str, limit: int) -> bool:
        if stored.empty or len(stored) < limit:
            return True
        last = stored["timestamp"].max()
        last_dt = last.to_pydatetime() if hasattr(last, "to_pydatetime") else last
        age_minutes = (datetime.now(timezone.utc) - last_dt).total_seconds() / 60.0
        return age_minutes > timeframe_minutes(timeframe) * 2

    def health(self) -> dict:
        info = self.provider.health()
        payload = info.to_dict()
        payload["configured_provider"] = self.config.market_data_provider
        payload["ctrader_api_approved"] = self.config.ctrader_api_approved
        return payload

    def latest_timestamp(self, symbol: str, timeframe: str) -> datetime | None:
        return latest_candle_time(self.session, normalise_symbol(symbol), normalise_timeframe(timeframe))
