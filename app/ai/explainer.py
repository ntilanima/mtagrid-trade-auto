"""AI explanation layer.

The assistant is deliberately downstream of the deterministic pipeline: it
receives computed indicators and returns readable commentary.  It has no
access to the risk gate, cannot approve or modify a signal, and has no
execution capability.  If an external language model is added later, it must
sit behind this same read-only boundary.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import Settings, settings
from app.market_data.base import MarketDataProvider
from app.market_data.service import MarketDataService
from app.strategies import EmaTrendStrategy

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "Educational commentary generated from deterministic indicators. "
    "It is not financial advice, cannot approve or modify a trade, and is not a prediction."
)


@dataclass
class Explanation:
    symbol: str
    timeframe: str
    as_of: str
    trend: str
    momentum: str
    volatility: str
    structure: str
    summary: str
    observations: list[str]
    data_source: str = "unknown"
    is_synthetic: bool = False
    #: Provenance and freshness travel with the note: a reader has to be able to
    #: tell an unverified feed or a stale bar from a current, verified one.
    provider: str = "unknown"
    provider_verified: bool | None = None
    stale: bool | None = None
    bar_age_minutes: float | None = None
    max_age_minutes: float | None = None
    bars: int = 0
    generated_at: str = ""
    advisory_only: bool = True
    can_execute: bool = False
    can_approve_trades: bool = False
    disclaimer: str = DISCLAIMER

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "as_of": self.as_of,
            "trend": self.trend,
            "momentum": self.momentum,
            "volatility": self.volatility,
            "structure": self.structure,
            "summary": self.summary,
            "observations": self.observations,
            "advisory_only": self.advisory_only,
            "can_execute": self.can_execute,
            "can_approve_trades": self.can_approve_trades,
            "disclaimer": self.disclaimer,
            "data_source": self.data_source,
            "is_synthetic": self.is_synthetic,
            "provider": self.provider,
            "provider_verified": self.provider_verified,
            "stale": self.stale,
            "bar_age_minutes": self.bar_age_minutes,
            "max_age_minutes": self.max_age_minutes,
            "bars": self.bars,
            "generated_at": self.generated_at,
        }


class MarketExplainer:
    """Rule-based narrative builder over the indicator frame."""

    def __init__(
        self,
        session: Session,
        config: Settings | None = None,
        provider: MarketDataProvider | None = None,
    ) -> None:
        self.session = session
        self.config = config or settings
        self.market = MarketDataService(session, self.config, provider)
        self.strategy = EmaTrendStrategy()

    def explain(self, symbol: str, timeframe: str, limit: int = 400) -> dict:
        bundle = self.market.get_candles(symbol, timeframe, limit=limit)
        prepared = self.strategy.prepare(bundle.frame)
        row = prepared.iloc[-1]
        previous = prepared.iloc[-2]

        close = float(row["close"])
        ema50 = float(row["ema50"])
        ema200 = float(row["ema200"])
        rsi_value = float(row["rsi14"])
        adx_value = float(row["adx14"])
        atr_value = float(row["atr14"])
        macd_hist = float(row["macd_hist"])
        support = row.get("support")
        resistance = row.get("resistance")

        if ema50 > ema200 and close > ema50:
            trend = "uptrend"
        elif ema50 < ema200 and close < ema50:
            trend = "downtrend"
        else:
            trend = "mixed / transition"

        if rsi_value >= 70:
            momentum = f"overbought (RSI {rsi_value:.1f})"
        elif rsi_value <= 30:
            momentum = f"oversold (RSI {rsi_value:.1f})"
        elif macd_hist > 0:
            momentum = f"positive but not stretched (RSI {rsi_value:.1f})"
        else:
            momentum = f"negative but not stretched (RSI {rsi_value:.1f})"

        atr_pct = (atr_value / close * 100.0) if close else 0.0
        if atr_pct >= 0.6:
            volatility = f"elevated ({atr_pct:.2f}% of price per bar)"
        elif atr_pct >= 0.25:
            volatility = f"normal ({atr_pct:.2f}% of price per bar)"
        else:
            volatility = f"compressed ({atr_pct:.2f}% of price per bar)"

        parts = []
        if support is not None and support == support:
            parts.append(f"support near {float(support):.5f}")
        if resistance is not None and resistance == resistance:
            parts.append(f"resistance near {float(resistance):.5f}")
        structure = ", ".join(parts) if parts else "no confirmed swing levels yet"

        observations = [
            f"Close {close:.5f} vs EMA50 {ema50:.5f} and EMA200 {ema200:.5f}.",
            f"ADX {adx_value:.1f} indicates {'a trending' if adx_value >= 25 else 'a weak or ranging'} market.",
            f"MACD histogram moved from {float(previous['macd_hist']):.6f} to {macd_hist:.6f}.",
            f"Volatility (ATR14) is {volatility}.",
        ]

        signal = self.strategy.evaluate(prepared) if len(prepared) > self.strategy.required_history else None
        if signal is not None:
            observations.append(
                f"A deterministic {signal.direction} setup exists on the latest closed bar "
                f"({'; '.join(signal.reasons)})."
            )
        else:
            observations.append("No deterministic setup qualifies on the latest closed bar.")

        summary = (
            f"{bundle.symbol} {bundle.timeframe}: {trend} with {momentum} momentum and "
            f"{volatility} volatility. Structure: {structure}. "
            "This description is explanatory only and never authorises a trade."
        )

        explanation = Explanation(
            symbol=bundle.symbol,
            timeframe=bundle.timeframe,
            as_of=row["timestamp"].isoformat(),
            trend=trend,
            momentum=momentum,
            volatility=volatility,
            structure=structure,
            summary=summary,
            observations=observations,
        )
        explanation.data_source = bundle.source
        explanation.is_synthetic = bundle.is_synthetic
        # Provenance and freshness come from the same bundle the numbers did, so
        # the note cannot describe a feed it did not read.
        meta = bundle.meta()
        explanation.provider = str(meta.get("provider") or "unknown")
        explanation.provider_verified = meta.get("provider_verified")
        explanation.stale = meta.get("stale")
        explanation.bar_age_minutes = meta.get("data_age_minutes")
        explanation.max_age_minutes = meta.get("max_age_minutes")
        explanation.bars = int(meta.get("rows") or 0)
        explanation.generated_at = datetime.now(timezone.utc).isoformat()
        return explanation.to_dict()
