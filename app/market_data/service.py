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
from app.market_data.storage import (
    delete_series,
    is_synthetic_source,
    latest_candle_time,
    load_candles,
    series_source,
    upsert_candles,
)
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
    provider_verified: bool | None = None
    max_age_minutes: float | None = None
    #: Set when the bars were read through one account's broker session rather than
    #: from the shared stored series. ``meta`` reports it so a consumer can say whose
    #: feed it is instead of implying a deployment-wide truth.
    account_id: str | None = None

    @property
    def symbol(self) -> str:
        return str(self.frame["symbol"].iloc[0])

    @property
    def timeframe(self) -> str:
        return str(self.frame["timeframe"].iloc[0])

    def meta(self) -> dict:
        age = self.quality.get("last_bar_age_minutes") if self.quality else None
        fresh = (
            bool(age is not None and self.max_age_minutes is not None and age <= self.max_age_minutes)
            if self.max_age_minutes is not None
            else None
        )
        stale = None if fresh is None else not fresh
        minutes_until_stale = (
            round(float(self.max_age_minutes) - float(age), 1)
            if age is not None and self.max_age_minutes is not None
            else None
        )
        last_candle_at = self.quality.get("end") if self.quality else None
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "account_id": self.account_id,
            "rows": int(len(self.frame)),
            "source": self.source,
            "is_synthetic": self.is_synthetic,
            "provider": self.provider,
            "provider_verified": self.provider_verified,
            "synced": self.synced,
            "warnings": self.warnings,
            "quality": self.quality,
            "last_candle_at": last_candle_at,
            "data_age_minutes": age,
            "max_age_minutes": self.max_age_minutes,
            "fresh": fresh,
            "stale": stale,
            #: Grouped forms of the fields above, so a consumer does not have to
            #: re-derive provenance or freshness (and cannot get it subtly wrong
            #: by, say, treating "unsynced" as "synthetic").
            "provenance": {
                "source": self.source,
                "provider": self.provider,
                "provider_verified": self.provider_verified,
                "is_synthetic": self.is_synthetic,
                "synced": self.synced,
                "last_candle_at": last_candle_at,
                "trusted": bool(self.provider_verified) and not self.is_synthetic,
            },
            "freshness": {
                "age_minutes": age,
                "max_age_minutes": self.max_age_minutes,
                "fresh": fresh,
                "stale": stale,
                "minutes_until_stale": minutes_until_stale,
            },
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
        #: Set by :meth:`sync` so the API can report a synthetic-to-real
        #: migration without re-deriving it from storage.
        self.last_sync_info: dict = {"replaced_synthetic": False, "removed": 0}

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
        self.last_sync_info = {"replaced_synthetic": False, "removed": 0}
        try:
            stats = upsert_candles(self.session, frame, symbol, timeframe, source)
        except DataSourceConflict:
            existing = series_source(self.session, symbol, timeframe)
            if (
                existing is None
                or not is_synthetic_source(existing)
                or is_synthetic_source(source)
            ):
                raise
            # A deployment that switches from the synthetic demo feed to a real
            # provider must not mix the two series, and must not keep serving
            # synthetic candles as if they were broker data.  Replacing the
            # synthetic series (delete, then insert) is explicit and logged; the
            # storage layer still refuses every other mix.
            removed = delete_series(self.session, symbol, timeframe)
            stats = upsert_candles(self.session, frame, symbol, timeframe, source)
            self.last_sync_info = {"replaced_synthetic": True, "removed": removed}
            logger.warning(
                "Replaced a synthetic candle series with genuine provider data",
                extra={
                    "event": "market_data_source_migrated",
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "removed": removed,
                    "source": source,
                },
            )
            metrics.increment("market_data_source_migrations")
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
        provider_is_real = not self.provider.is_synthetic
        stored_is_synthetic = self._frame_is_synthetic(stored)
        if auto_sync and (
            self._needs_sync(stored, timeframe, limit)
            or (provider_is_real and stored_is_synthetic)
        ):
            try:
                self.sync(symbol, timeframe, limit=limit, end=end)
                synced = True
            except (ProviderError, DataSourceConflict, ValueError) as exc:
                if provider_is_real and stored_is_synthetic:
                    # Serving the synthetic series while reporting a real
                    # provider would be a silent substitution.  Fail closed.
                    raise MarketDataError(
                        f"No genuine {symbol} {timeframe} candles are available and "
                        f"the stored series is synthetic ({exc}). "
                        "The console will not present simulated prices as cTrader data."
                    ) from exc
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
        if provider_is_real and self._frame_is_synthetic(stored):
            raise MarketDataError(
                f"The stored {symbol} {timeframe} series is synthetic; refusing to "
                f"present it while {self.provider.name!r} is the configured provider."
            )

        source = str(stored["source"].iloc[0])
        health = self.provider.health()
        return MarketDataBundle(
            frame=stored,
            source=source,
            is_synthetic=self._frame_is_synthetic(stored),
            quality=quality_report(stored, timeframe),
            synced=synced,
            provider=self.provider.name,
            warnings=warnings,
            provider_verified=health.verified,
            max_age_minutes=self.config.max_bar_age_minutes(timeframe),
        )

    @staticmethod
    def _frame_is_synthetic(frame: pd.DataFrame) -> bool:
        if frame.empty or "source" not in frame.columns:
            return False
        return is_synthetic_source(str(frame["source"].iloc[0]))

    def _needs_sync(self, stored: pd.DataFrame, timeframe: str, limit: int) -> bool:
        if stored.empty or len(stored) < limit:
            return True
        last = stored["timestamp"].max()
        last_dt = last.to_pydatetime() if hasattr(last, "to_pydatetime") else last
        age_minutes = (datetime.now(timezone.utc) - last_dt).total_seconds() / 60.0
        #: The strategy needs the newest closed bar. Leave a quarter-bar grace
        #: for the provider to publish the close, then sync; the old 2x rule let
        #: a whole H1 close be missing before any fetch was attempted.
        return age_minutes > timeframe_minutes(timeframe) * 1.25

    def health(self) -> dict:
        info = self.provider.health()
        payload = info.to_dict()
        payload["configured_provider"] = self.config.market_data_provider
        payload["ctrader_api_approved"] = self.config.ctrader_api_approved
        payload["provider_verified"] = payload.get("verified")
        payload["fallback_active"] = bool(
            self.provider.is_synthetic and self.config.market_data_provider != "synthetic"
        )
        if payload["fallback_active"]:
            payload["fallback_reason"] = (
                "cTrader is configured but approval or credentials are missing, "
                "so the clearly labelled simulated feed is in use."
            )
        return payload

    def latest_timestamp(self, symbol: str, timeframe: str) -> datetime | None:
        return latest_candle_time(self.session, normalise_symbol(symbol), normalise_timeframe(timeframe))
