"""Autonomous market-universe scanner.

Discovers, filters, scores, ranks and selects the instruments an autonomous
engine evaluates — without the operator having to pick pairs by hand.

Two modes:

* **AUTOMATIC** — start from the broker's available symbols, keep only the
  supported instruments in the permitted asset classes, drop excluded/disabled
  ones, assess spread / volatility / activity / data quality / session
  suitability, score and rank them, then select the best within the
  monitored/position limits.
* **MANUAL** — evaluate only the instruments the operator selected.

The scanner is deliberate about I/O: it reads through a small
:class:`UniverseSource` (instruments, quotes, candles, open positions), so it is
unit-tested with deterministic data and never guesses. It distinguishes, per
instrument: available, eligible, monitored, opportunity, blocked and
active-position — and it never assumes a broker symbol is tradable or that every
pair has usable data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

import pandas as pd

from app.market_data.instruments import INSTRUMENTS, TIMEFRAMES, get_instrument

__all__ = [
    "ASSET_CLASSES",
    "InstrumentCandidate",
    "MarketUniverseScanner",
    "UniverseConfig",
    "UniverseReport",
    "UniverseSource",
    "asset_class_for",
    "compute_metrics",
]

#: Asset classes this platform models. A symbol outside these is "available" on
#: the broker but never "eligible".
ASSET_CLASSES: tuple[str, ...] = ("fx", "metal")

#: Composite weights. They sum to 1.0; documented so a score is explainable.
WEIGHT_SPREAD = 0.35
WEIGHT_VOLATILITY = 0.30
WEIGHT_ACTIVITY = 0.20
WEIGHT_DATA = 0.15
#: A preferred instrument gets this bonus, clamped so it never exceeds 1.0.
PREFERRED_BONUS = 0.10
#: Tuning reference for the activity score: 4 bps/bar is a typical active FX H1
#: bar; at or above it the activity score saturates.
ACTIVITY_REFERENCE_RETURN = 0.0004
#: ATR(period) bars used for the volatility reading.
ATR_PERIOD = 14
#: Minimum bars a sample needs before its volatility/activity is trusted.
MIN_SAMPLE_BARS = ATR_PERIOD + 2


def asset_class_for(symbol: str) -> str:
    """The asset class of a supported instrument (``fx`` or ``metal``)."""

    instrument = INSTRUMENTS.get((symbol or "").strip().upper())
    if instrument is None:
        return "unknown"
    return "metal" if instrument.base == "XAU" else "fx"


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class UniverseConfig:
    """The resolved scanner policy for one scope."""

    mode: str = "manual"  # automatic | manual
    asset_classes: tuple[str, ...] = ASSET_CLASSES
    preferred: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    max_monitored: int = 8
    min_score: float = 0.0
    max_spread_pips: float = 2.0
    min_volatility_atr_pct: float = 0.0
    max_positions_per_currency: int = 2
    assessment_timeframe: str = "H1"
    reassess_seconds: int = 300

    @property
    def automatic(self) -> bool:
        return str(self.mode).lower() == "automatic"

    @classmethod
    def from_values(cls, values: dict[str, Any] | None) -> "UniverseConfig":
        """Build from a resolved config section, tolerating missing keys."""

        v = dict(values or {})

        def as_tuple(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
            raw = v.get(key, default)
            if isinstance(raw, str):
                raw = [item for item in raw.split(",") if item.strip()]
            return tuple(
                str(item).strip().upper() for item in (raw or default) if str(item).strip()
            )

        def as_float(key: str, default: float) -> float:
            try:
                return float(v.get(key, default))
            except (TypeError, ValueError):
                return default

        def as_int(key: str, default: int) -> int:
            try:
                return int(v.get(key, default))
            except (TypeError, ValueError):
                return default

        classes = v.get("asset_classes")
        if isinstance(classes, str):
            classes = [c for c in classes.split(",") if c.strip()]
        classes = tuple(
            str(c).strip().lower() for c in (classes or ASSET_CLASSES) if str(c).strip()
        )
        classes = tuple(dict.fromkeys(classes))
        classes = tuple(c for c in classes if c in ASSET_CLASSES) or ASSET_CLASSES
        mode = str(v.get("mode", "manual")).strip().lower()
        if mode not in ("automatic", "manual"):
            mode = "manual"
        return cls(
            mode=mode,
            asset_classes=classes,
            preferred=as_tuple("preferred_instruments", ()),
            excluded=as_tuple("excluded_instruments", ()),
            max_monitored=max(1, as_int("max_monitored", 8)),
            min_score=_clamp(as_float("min_suitability_score", 0.0)),
            max_spread_pips=max(0.01, as_float("max_spread_pips", 2.0)),
            min_volatility_atr_pct=max(0.0, as_float("min_volatility_atr_pct", 0.0)),
            max_positions_per_currency=max(1, as_int("max_positions_per_currency", 2)),
            assessment_timeframe=str(v.get("assessment_timeframe", "H1")).strip().upper()
            or "H1",
            reassess_seconds=max(10, as_int("reassess_seconds", 300)),
        )


@dataclass
class InstrumentCandidate:
    """One instrument's place in the universe, after assessment."""

    symbol: str
    asset_class: str = "unknown"
    available: bool = True
    eligible: bool = False
    monitored: bool = False
    opportunity: bool = False
    blocked: bool = False
    active_position: bool = False
    score: float = 0.0
    rank: int | None = None
    spread_pips: float | None = None
    atr_pct: float | None = None
    activity: float | None = None
    data_ok: bool = False
    session_ok: bool = True
    reasons: list[str] = field(default_factory=list)

    def state(self) -> str:
        """One word for the dashboard, in the scanner's own vocabulary."""

        if self.active_position:
            return "ACTIVE_POSITION"
        if self.blocked:
            return "BLOCKED"
        if self.monitored:
            return "MONITORED"
        if self.opportunity:
            return "OPPORTUNITY"
        if self.eligible:
            return "ELIGIBLE"
        return "AVAILABLE" if self.available else "UNAVAILABLE"

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "asset_class": self.asset_class,
            "state": self.state(),
            "available": self.available,
            "eligible": self.eligible,
            "monitored": self.monitored,
            "opportunity": self.opportunity,
            "blocked": self.blocked,
            "active_position": self.active_position,
            "score": round(self.score, 4),
            "rank": self.rank,
            "spread_pips": None if self.spread_pips is None else round(self.spread_pips, 2),
            "atr_pct": None if self.atr_pct is None else round(self.atr_pct, 4),
            "activity": None if self.activity is None else round(self.activity, 4),
            "data_ok": self.data_ok,
            "session_ok": self.session_ok,
            "reasons": list(self.reasons),
        }


@dataclass
class UniverseReport:
    """The scanner's answer for one scan: every candidate plus grouped views."""

    mode: str
    generated_at: str
    candidates: list[InstrumentCandidate] = field(default_factory=list)

    def _symbols(self, predicate: Callable[[InstrumentCandidate], bool]) -> list[str]:
        return [c.symbol for c in self.candidates if predicate(c)]

    def ranked(self) -> list[InstrumentCandidate]:
        return sorted(
            self.candidates,
            key=lambda c: (c.rank is None, c.rank or 0, -c.score, c.symbol),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "generated_at": self.generated_at,
            "counts": {
                "available": len(self._symbols(lambda c: c.available)),
                "eligible": len(self._symbols(lambda c: c.eligible)),
                "monitored": len(self._symbols(lambda c: c.monitored)),
                "opportunity": len(self._symbols(lambda c: c.opportunity)),
                "blocked": len(self._symbols(lambda c: c.blocked)),
                "active_position": len(self._symbols(lambda c: c.active_position)),
            },
            "available": self._symbols(lambda c: c.available),
            "eligible": self._symbols(lambda c: c.eligible),
            "monitored": self._symbols(lambda c: c.monitored),
            "opportunities": self._symbols(lambda c: c.opportunity),
            "blocked": {
                c.symbol: list(c.reasons) for c in self.candidates if c.blocked
            },
            "active_positions": self._symbols(lambda c: c.active_position),
            "instruments": [c.to_dict() for c in self.ranked()],
        }


class UniverseSource:
    """What the scanner reads. Adapters implement this over a broker/feed.

    Every method returns honest data or an empty answer; none of them invent a
    quote, a candle or a position.
    """

    def available_symbols(self) -> list[str]:  # pragma: no cover - interface
        raise NotImplementedError

    def quote(self, symbol: str) -> Any | None:  # pragma: no cover - interface
        raise NotImplementedError

    def candles(self, symbol: str, timeframe: str, limit: int) -> Any:  # pragma: no cover
        raise NotImplementedError

    def open_symbols(self) -> list[str]:  # pragma: no cover - interface
        raise NotImplementedError



def _as_frame(rows: Any) -> pd.DataFrame:
    """Normalise whatever a source returns into an OHLCV frame, sorted by time."""

    if isinstance(rows, pd.DataFrame):
        frame = rows.copy()
    else:
        frame = pd.DataFrame(list(rows or []))
    if frame.empty:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
    for column in ("open", "high", "low", "close", "volume"):
        if column not in frame.columns:
            frame[column] = 0.0
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if "timestamp" not in frame.columns:
        frame["timestamp"] = pd.NaT
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    if not frame.empty:
        frame = frame.sort_values("timestamp").reset_index(drop=True)
    return frame


def compute_metrics(
    rows: Any,
    timeframe: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Volatility, activity and data-integrity readings for one instrument.

    Returns ``atr_pct`` (ATR as a percentage of price), ``activity`` (0–1),
    ``data_ok`` and any integrity ``reasons`` (missing/duplicate bars, invalid
    OHLC, staleness). It never fabricates: an empty sample is ``data_ok=False``.
    """

    frame = _as_frame(rows)
    reasons: list[str] = []
    metrics: dict[str, Any] = {
        "atr_pct": None,
        "activity": None,
        "data_ok": False,
        "bars": int(len(frame)),
        "reasons": reasons,
    }
    if len(frame) < MIN_SAMPLE_BARS:
        reasons.append(f"DATA_INSUFFICIENT ({len(frame)} bars)")
        return metrics

    if (frame["high"] < frame["low"]).any() or (
        frame[["open", "high", "low", "close"]] <= 0
    ).any().any():
        reasons.append("DATA_INVALID_OHLC")

    stamps = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
    valid_stamps = stamps.dropna()
    duplicates = int(len(valid_stamps) - valid_stamps.nunique())
    if duplicates > 0:
        reasons.append(f"DATA_DUPLICATE ({duplicates})")

    minutes = int(TIMEFRAMES.get(str(timeframe).strip().upper(), 60))
    missing = 0
    if len(valid_stamps) >= 2:
        deltas = valid_stamps.diff().dropna().dt.total_seconds() / 60.0
        for delta in deltas:
            if delta > minutes * 1.5:
                missing += max(0, int(round(delta / minutes)) - 1)
    if missing > 0:
        reasons.append(f"DATA_GAPS ({missing})")

    reference = now or datetime.now(timezone.utc)
    if len(valid_stamps):
        last = valid_stamps.iloc[-1].to_pydatetime()
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        age_minutes = (reference - last).total_seconds() / 60.0
        if age_minutes > minutes * 3:
            reasons.append(f"DATA_STALE ({age_minutes:.0f}m)")

    high, low, close = frame["high"], frame["low"], frame["close"]
    prev_close = close.shift(1)
    true_range = pd.concat(
        [(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    atr = true_range.rolling(ATR_PERIOD).mean().iloc[-1]
    last_close = float(close.iloc[-1])
    if pd.notna(atr) and last_close > 0:
        metrics["atr_pct"] = float(atr) / last_close * 100.0

    returns = close.pct_change().dropna().abs()
    if len(returns):
        metrics["activity"] = _clamp(float(returns.mean()) / ACTIVITY_REFERENCE_RETURN)

    blocking = ("DATA_INVALID_OHLC", "DATA_STALE", "DATA_INSUFFICIENT")
    metrics["data_ok"] = duplicates == 0 and not any(
        marker in reason for reason in reasons for marker in blocking
    )
    return metrics



class MarketUniverseScanner:
    """Score, rank and select instruments for an autonomous engine."""

    def __init__(
        self,
        config: UniverseConfig | None = None,
        *,
        session_check: Callable[[], tuple[bool, str]] | None = None,
    ) -> None:
        self.config = config or UniverseConfig()
        #: An optional trading-session filter. A filter outage must never block
        #: scanning (the risk gate still refuses out-of-session entries); the
        #: scanner simply treats "unknown" as "session open".
        self._session_check = session_check

    # --- discovery -----------------------------------------------------
    def available_symbols(self, source: UniverseSource) -> list[str]:
        """Supported instruments the source offers, de-duplicated and uppercased."""

        try:
            raw = source.available_symbols() or []
        except Exception:  # noqa: BLE001 - a source failure is "nothing available"
            return []
        seen: list[str] = []
        for item in raw:
            key = str(item).strip().upper()
            if key in INSTRUMENTS and key not in seen:
                seen.append(key)
        return seen

    def _session(self) -> tuple[bool, str]:
        if self._session_check is None:
            return True, ""
        try:
            return self._session_check()
        except Exception:  # noqa: BLE001 - unknown session is not "closed"
            return True, ""

    # --- assessment ----------------------------------------------------
    def _score(self, candidate: InstrumentCandidate) -> float:
        cfg = self.config
        spread_component = 0.0
        if candidate.spread_pips is not None and cfg.max_spread_pips > 0:
            spread_component = _clamp(1.0 - candidate.spread_pips / cfg.max_spread_pips)
        vol_component = 0.0
        if candidate.atr_pct is not None:
            floor = cfg.min_volatility_atr_pct
            # A 0.5% ATR/price reading is a healthy H1 FX bar; saturate above it.
            ceiling = max(floor * 4.0, 0.5)
            if ceiling > floor:
                vol_component = _clamp((candidate.atr_pct - floor) / (ceiling - floor))
            else:
                vol_component = _clamp(candidate.atr_pct / max(ceiling, 1e-9))
        activity_component = candidate.activity if candidate.activity is not None else 0.0
        data_component = 1.0 if candidate.data_ok else 0.0
        score = (
            WEIGHT_SPREAD * spread_component
            + WEIGHT_VOLATILITY * vol_component
            + WEIGHT_ACTIVITY * activity_component
            + WEIGHT_DATA * data_component
        )
        if candidate.symbol in cfg.preferred:
            score = min(1.0, score + PREFERRED_BONUS)
        return round(_clamp(score), 6)


    def _assess(
        self,
        symbol: str,
        source: UniverseSource,
        *,
        now: datetime,
        session_ok: bool,
        session_reason: str,
        open_symbols: set[str],
        signal_symbols: dict[str, bool] | None,
    ) -> InstrumentCandidate:
        cfg = self.config
        candidate = InstrumentCandidate(
            symbol=symbol,
            asset_class=asset_class_for(symbol),
            available=True,
        )
        reasons = candidate.reasons
        candidate.active_position = symbol in open_symbols

        if candidate.asset_class not in cfg.asset_classes:
            candidate.blocked = True
            reasons.append(f"ASSET_CLASS_EXCLUDED ({candidate.asset_class})")
        if symbol in cfg.excluded:
            candidate.blocked = True
            reasons.append("EXCLUDED")
        candidate.session_ok = session_ok
        if not session_ok:
            candidate.blocked = True
            reasons.append(
                f"SESSION_CLOSED ({session_reason})" if session_reason else "SESSION_CLOSED"
            )

        spread_pips: float | None = None
        try:
            quote = source.quote(symbol)
        except Exception:  # noqa: BLE001 - no quote is not a crash
            quote = None
        if quote is not None:
            bid = float(getattr(quote, "bid", 0.0) or 0.0)
            ask = float(getattr(quote, "ask", 0.0) or 0.0)
            if bid > 0 and ask > 0:
                pip = get_instrument(symbol).pip_size
                spread_pips = (ask - bid) / pip
                candidate.spread_pips = spread_pips
        if spread_pips is None:
            reasons.append("NO_QUOTE")
        elif spread_pips > cfg.max_spread_pips:
            candidate.blocked = True
            reasons.append(
                f"SPREAD_TOO_WIDE ({spread_pips:.2f}>{cfg.max_spread_pips:.2f})"
            )

        try:
            rows = source.candles(symbol, cfg.assessment_timeframe, 120)
        except Exception:  # noqa: BLE001 - no data is a state, not a crash
            rows = []
        metrics = compute_metrics(rows, cfg.assessment_timeframe, now=now)
        candidate.atr_pct = metrics["atr_pct"]
        candidate.activity = metrics["activity"]
        candidate.data_ok = metrics["data_ok"]
        reasons.extend(metrics["reasons"])
        if not metrics["data_ok"]:
            candidate.blocked = True
        if (
            metrics["atr_pct"] is not None
            and metrics["atr_pct"] < cfg.min_volatility_atr_pct
        ):
            candidate.blocked = True
            reasons.append(
                f"VOLATILITY_LOW ({metrics['atr_pct']:.3f}<{cfg.min_volatility_atr_pct:.3f})"
            )

        candidate.score = self._score(candidate)
        if candidate.blocked:
            candidate.eligible = False
        else:
            candidate.eligible = (
                spread_pips is not None
                and candidate.data_ok
                and candidate.score >= cfg.min_score
            )
            if not candidate.eligible and candidate.score < cfg.min_score:
                reasons.append(f"SCORE_LOW ({candidate.score:.2f}<{cfg.min_score:.2f})")
        if signal_symbols is not None:
            candidate.opportunity = bool(signal_symbols.get(symbol))
        return candidate


    # --- the scan ------------------------------------------------------
    def scan(
        self,
        source: UniverseSource,
        *,
        now: datetime | None = None,
        signal_symbols: dict[str, bool] | None = None,
    ) -> UniverseReport:
        """Assess every available instrument and rank the eligible ones."""

        moment = now or datetime.now(timezone.utc)
        session_ok, session_reason = self._session()
        try:
            open_symbols = {str(s).strip().upper() for s in (source.open_symbols() or [])}
        except Exception:  # noqa: BLE001 - no positions is a safe default
            open_symbols = set()

        candidates = [
            self._assess(
                symbol,
                source,
                now=moment,
                session_ok=session_ok,
                session_reason=session_reason,
                open_symbols=open_symbols,
                signal_symbols=signal_symbols,
            )
            for symbol in self.available_symbols(source)
        ]
        eligible = [c for c in candidates if c.eligible]
        eligible.sort(key=lambda c: (-c.score, c.symbol))
        for rank, candidate in enumerate(eligible, start=1):
            candidate.rank = rank
        return UniverseReport(
            mode=self.config.mode,
            generated_at=moment.isoformat(),
            candidates=candidates,
        )

    # --- selection -----------------------------------------------------
    def select(
        self,
        report: UniverseReport,
        *,
        max_monitored: int | None = None,
        open_symbols: list[str] | None = None,
    ) -> list[str]:
        """Choose the instruments to evaluate this cycle.

        Active-position symbols are always included so their book keeps being
        managed. The rest are the best-ranked eligible instruments up to
        ``max_monitored``. Opening more than one *correlated* position is refused
        later by the risk gate (``max_positions_per_currency``); monitoring
        broadly is intentional and does not open anything.
        """

        cap = max(
            1,
            int(max_monitored if max_monitored is not None else self.config.max_monitored),
        )
        open_set = {str(s).strip().upper() for s in (open_symbols or [])}
        chosen: list[str] = []
        for candidate in report.candidates:
            active = candidate.active_position or candidate.symbol in open_set
            if active and candidate.symbol not in chosen:
                chosen.append(candidate.symbol)
                candidate.monitored = True
        for candidate in sorted(
            (c for c in report.candidates if c.eligible),
            key=lambda c: (-c.score, c.symbol),
        ):
            if len(chosen) >= cap:
                break
            if candidate.symbol in chosen:
                continue
            chosen.append(candidate.symbol)
            candidate.monitored = True
        return chosen

