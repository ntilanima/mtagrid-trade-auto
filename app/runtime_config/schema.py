"""Typed runtime settings.

One definition drives three things: API validation, the JSON schema the console
renders, and the defaults. There is no second list to keep in sync.

Metadata attached to each field (``json_schema_extra``) tells the UI how to
render it and tells the operator what applying it costs:

* ``label`` / ``help``    — human text, never a raw variable name;
* ``min`` / ``max`` / ``step`` / ``unit`` — input bounds;
* ``options``             — enum values for a select;
* ``requires_restart``    — persisted, applied on the next start;
* ``requires_reconnect``  — persisted, applied on the next adapter/provider;
* ``advanced``            — hidden until the operator enables the advanced view.

Safety controls are deliberately **not** part of this schema.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

SESSION_NAMES = ("sydney", "tokyo", "london", "new_york")
TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"


def num(
    default: float | int,
    *,
    label: str,
    help_text: str,
    minimum: float,
    maximum: float,
    step: float | None = None,
    unit: str | None = None,
    advanced: bool = False,
    requires_restart: bool = False,
    requires_reconnect: bool = False,
) -> Any:
    return Field(
        default,
        ge=minimum,
        le=maximum,
        json_schema_extra={
            "label": label,
            "help": help_text,
            "min": minimum,
            "max": maximum,
            "step": step if step is not None else (0.01 if isinstance(default, float) else 1),
            "unit": unit,
            "advanced": advanced,
            "requires_restart": requires_restart,
            "requires_reconnect": requires_reconnect,
            "kind": "number",
        },
    )


def flag(
    default: bool,
    *,
    label: str,
    help_text: str,
    advanced: bool = False,
) -> Any:
    return Field(
        default,
        json_schema_extra={
            "label": label,
            "help": help_text,
            "advanced": advanced,
            "requires_restart": False,
            "requires_reconnect": False,
            "kind": "boolean",
        },
    )


def text(
    default: str,
    *,
    label: str,
    help_text: str,
    advanced: bool = False,
    requires_restart: bool = False,
    options: tuple[str, ...] | None = None,
    max_length: int = 64,
) -> Any:
    return Field(
        default,
        max_length=max_length,
        json_schema_extra={
            "label": label,
            "help": help_text,
            "advanced": advanced,
            "requires_restart": requires_restart,
            "requires_reconnect": False,
            "kind": "select" if options else "string",
            "options": list(options) if options else None,
        },
    )


class GeneralSettings(BaseModel):
    """Display and default-selection preferences (not account settings)."""

    app_display_name: str = text(
        "MtaaGrid Auto",
        label="Application name",
        help_text="Shown in the console header and page titles. Display only.",
        max_length=48,
    )
    display_currency: Literal["USD", "EUR", "KES"] = text(
        "USD",
        label="Display currency",
        help_text="Formatting preference for the console. It does not convert balances.",
        options=("USD", "EUR", "KES"),
    )
    default_symbol: str = text(
        "EURUSD",
        label="Default symbol",
        help_text="Preselected instrument on the analysis and terminal pages.",
    )
    default_timeframe: str = text(
        "H1",
        label="Default timeframe",
        help_text="Preselected timeframe. Must be one of the configured timeframes.",
        options=("M5", "M15", "M30", "H1", "H4", "D1"),
    )
    watchlist: list[str] = Field(
        default_factory=lambda: [
            "EURUSD",
            "GBPUSD",
            "USDJPY",
            "USDCHF",
            "AUDUSD",
            "USDCAD",
            "NZDUSD",
        ],
        min_length=1,
        max_length=20,
        json_schema_extra={
            "label": "Watchlist",
            "help": "Instruments scanned by the console and the multi-symbol scan.",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    refresh_interval_seconds: int = num(
        15,
        label="Refresh interval",
        help_text="How often the console re-reads status. 5–300 seconds.",
        minimum=5,
        maximum=300,
        step=5,
        unit="s",
    )
    timezone: str = text(
        "UTC",
        label="Display time zone",
        help_text="IANA name used for time labels in the console (e.g. Africa/Nairobi).",
        max_length=48,
    )
    show_simulated_banners: bool = flag(
        True,
        label="Show simulated-data banners",
        help_text="Keep the SAMPLE / SIMULATED labels visible. Turning this off does not change any data.",
    )

    @field_validator("watchlist")
    @classmethod
    def _normalise_watchlist(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip().upper() for item in value if item and item.strip()]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("watchlist entries must be unique")
        for symbol in cleaned:
            if len(symbol) != 6 or not symbol.isalpha():
                raise ValueError(f"{symbol!r} is not a 6-letter FX symbol")
        return cleaned


class RiskSettings(BaseModel):
    """Money limits. Every value here is enforced by app/risk/gate.py."""

    risk_per_trade_pct: float = num(
        0.25,
        label="Risk per trade",
        help_text="Maximum planned loss for one trade, as a percentage of equity.",
        minimum=0.01,
        maximum=5.0,
        step=0.05,
        unit="%",
    )
    daily_loss_limit_pct: float = num(
        1.0,
        label="Daily loss limit",
        help_text="New entries stop once realised P&L for the day breaches this.",
        minimum=0.1,
        maximum=20.0,
        step=0.1,
        unit="%",
    )
    weekly_loss_limit_pct: float = num(
        3.0,
        label="Weekly loss limit",
        help_text="Rolling ISO-week realised-loss ceiling.",
        minimum=0.1,
        maximum=50.0,
        step=0.1,
        unit="%",
    )
    monthly_loss_limit_pct: float = num(
        8.0,
        label="Monthly loss limit",
        help_text="Calendar-month realised-loss ceiling.",
        minimum=0.5,
        maximum=50.0,
        step=0.5,
        unit="%",
    )
    max_drawdown_pct: float = num(
        10.0,
        label="Maximum drawdown",
        help_text="Equity drawdown from the high-water mark at which new entries stop.",
        minimum=1.0,
        maximum=50.0,
        step=0.5,
        unit="%",
    )
    max_consecutive_losses: int = num(
        4,
        label="Maximum consecutive losses",
        help_text="Pause new entries after this many losing trades in a row.",
        minimum=1,
        maximum=20,
    )
    max_daily_trades: int = num(
        6,
        label="Maximum daily trades",
        help_text="Hard cap per day. Counted durably, so a restart does not reset it.",
        minimum=1,
        maximum=100,
    )
    max_open_positions: int = num(
        3,
        label="Maximum open positions",
        help_text="Total simultaneous positions on the account.",
        minimum=1,
        maximum=50,
    )
    max_positions_per_symbol: int = num(
        1,
        label="Maximum positions per symbol",
        help_text="1 keeps the original one-position-per-symbol rule.",
        minimum=1,
        maximum=10,
    )
    max_positions_per_currency: int = num(
        2,
        label="Maximum correlated positions",
        help_text="Open positions that may share a base or quote currency.",
        minimum=1,
        maximum=20,
    )
    max_open_risk_pct: float = num(
        1.0,
        label="Maximum total open risk",
        help_text="Sum of planned losses across open positions, as a percentage of equity.",
        minimum=0.1,
        maximum=10.0,
        step=0.1,
        unit="%",
    )
    max_spread_pips: float = num(
        2.0,
        label="Maximum spread",
        help_text="Refuse a signal when the executable quote is wider than this.",
        minimum=0.1,
        maximum=20.0,
        step=0.1,
        unit="pips",
    )
    min_reward_risk: float = num(
        1.5,
        label="Minimum reward:risk",
        help_text="Reject setups whose target is closer than this multiple of the stop.",
        minimum=0.5,
        maximum=5.0,
        step=0.1,
    )
    max_lot_size: float = num(
        5.0,
        label="Maximum lot size",
        help_text="Absolute cap applied after position sizing.",
        minimum=0.01,
        maximum=100.0,
        step=0.01,
        unit="lots",
    )
    max_quote_age_minutes: float = num(
        5.0,
        label="Maximum quote age",
        help_text="Refuse to trade on a quote older than this.",
        minimum=0.5,
        maximum=60.0,
        step=0.5,
        unit="min",
    )
    max_gross_exposure_pct: float = num(
        500.0,
        label="Maximum gross exposure",
        help_text=(
            "Open notional across every position, as a percentage of equity. "
            "500% means five times equity may be open at once."
        ),
        minimum=10.0,
        maximum=1000.0,
        step=10.0,
        unit="%",
        advanced=True,
    )
    max_symbol_exposure_pct: float = num(
        200.0,
        label="Maximum exposure per symbol",
        help_text="Notional allowed on one instrument, as a percentage of equity.",
        minimum=10.0,
        maximum=1000.0,
        step=10.0,
        unit="%",
        advanced=True,
    )
    max_currency_exposure_pct: float = num(
        300.0,
        label="Maximum exposure per currency",
        help_text=(
            "Notional allowed on one currency leg (base or quote), as a "
            "percentage of equity."
        ),
        minimum=10.0,
        maximum=1000.0,
        step=10.0,
        unit="%",
        advanced=True,
    )


class StrategySettings(BaseModel):
    """The parameters the implemented strategy actually reads.

    ``EmaTrendConfig`` is the source of truth; every field here maps onto it.
    Indicators the strategy does not consume (MACD, Bollinger, Stochastic RSI)
    are computed for the dashboard but are not presented as entry rules.
    """

    ema_fast: int = num(50, label="Fast EMA", help_text="Pullback reference EMA.", minimum=5, maximum=200)
    ema_slow: int = num(200, label="Slow EMA", help_text="Trend filter EMA; must exceed the fast EMA.", minimum=20, maximum=400)
    rsi_period: int = num(14, label="RSI period", help_text="Momentum window.", minimum=2, maximum=50)
    atr_period: int = num(14, label="ATR period", help_text="Volatility window used for the stop.", minimum=2, maximum=50)
    adx_period: int = num(14, label="ADX period", help_text="Trend-strength window.", minimum=2, maximum=50)
    adx_min: float = num(20.0, label="ADX floor", help_text="Minimum trend strength for an entry.", minimum=0.0, maximum=60.0, step=0.5)
    rsi_buy_min: float = num(50.0, label="RSI buy floor", help_text="Lowest RSI accepted for a long.", minimum=0.0, maximum=100.0, step=0.5)
    rsi_buy_max: float = num(68.0, label="RSI buy ceiling", help_text="Highest RSI accepted for a long (avoid exhaustion).", minimum=0.0, maximum=100.0, step=0.5)
    rsi_sell_min: float = num(32.0, label="RSI sell floor", help_text="Lowest RSI accepted for a short.", minimum=0.0, maximum=100.0, step=0.5)
    rsi_sell_max: float = num(50.0, label="RSI sell ceiling", help_text="Highest RSI accepted for a short.", minimum=0.0, maximum=100.0, step=0.5)
    atr_stop_mult: float = num(1.5, label="ATR stop multiple", help_text="Stop distance = this × ATR.", minimum=0.5, maximum=5.0, step=0.1)
    reward_risk_target: float = num(2.0, label="Reward target (R)", help_text="Take-profit distance as a multiple of risk.", minimum=0.5, maximum=5.0, step=0.1)
    pullback_lookback: int = num(8, label="Pullback lookback", help_text="Bars inspected for the pullback/reclaim condition. Only used by ema_trend_rsi_adx.", minimum=1, maximum=50)
    cross_lookback: int = num(1, label="Cross lookback", help_text="Bars inspected for the EMA cross. Only used by ema_cross.", minimum=1, maximum=5)

    # --- mean reversion (rsi_reversal, hybrid_regime) ----------------------
    rsi_oversold: float = num(
        30.0,
        label="RSI oversold level",
        help_text="RSI level a decline must come back up through. Used by rsi_reversal and hybrid_regime.",
        minimum=0.0,
        maximum=100.0,
        step=0.5,
    )
    rsi_overbought: float = num(
        70.0,
        label="RSI overbought level",
        help_text="RSI level a rally must come back down through. Used by rsi_reversal and hybrid_regime.",
        minimum=0.0,
        maximum=100.0,
        step=0.5,
    )
    adx_max: float = num(
        20.0,
        label="ADX ceiling",
        help_text="Above this the mean-reversion rule stands down: extremes continue in trends. Used by rsi_reversal.",
        minimum=0.0,
        maximum=60.0,
        step=0.5,
    )

    # --- MACD periods (macd_momentum, multi_confirmation) -----------------
    macd_fast: int = num(
        12,
        label="MACD fast EMA",
        help_text="Fast leg of the MACD this strategy computes. Used by macd_momentum and multi_confirmation.",
        minimum=2,
        maximum=50,
    )
    macd_slow: int = num(
        26,
        label="MACD slow EMA",
        help_text="Slow leg of the MACD; must exceed the fast leg.",
        minimum=3,
        maximum=100,
    )
    macd_signal: int = num(
        9,
        label="MACD signal EMA",
        help_text="Signal leg of the MACD histogram.",
        minimum=2,
        maximum=50,
    )

    # --- squeeze breakout (breakout) --------------------------------------
    breakout_lookback: int = num(
        20,
        label="Breakout lookback",
        help_text="Bars whose high/low define the level a close must break. Used by breakout.",
        minimum=2,
        maximum=100,
    )
    squeeze_lookback: int = num(
        50,
        label="Squeeze lookback",
        help_text="Bars of bandwidth history the squeeze is measured against. Used by breakout.",
        minimum=5,
        maximum=200,
    )
    squeeze_quantile: float = num(
        0.30,
        label="Squeeze quantile",
        help_text="Tightest fraction of that history that counts as squeezed. Used by breakout.",
        minimum=0.05,
        maximum=0.95,
        step=0.05,
    )

    @model_validator(mode="after")
    def _consistency(self) -> StrategySettings:
        if self.ema_slow <= self.ema_fast:
            raise ValueError("slow EMA must be greater than the fast EMA")
        if not 0 <= self.rsi_buy_min < self.rsi_buy_max <= 100:
            raise ValueError("RSI buy range must satisfy 0 <= min < max <= 100")
        if not 0 <= self.rsi_sell_min < self.rsi_sell_max <= 100:
            raise ValueError("RSI sell range must satisfy 0 <= min < max <= 100")
        #: The strategies refuse these combinations, so the form must too — a setting
        #: that saves here and raises there is a promise the console cannot keep.
        if not 0 < self.rsi_oversold < self.rsi_overbought < 100:
            raise ValueError("RSI oversold must be below overbought, both inside 0-100")
        if self.macd_slow <= self.macd_fast:
            raise ValueError("MACD slow EMA must be greater than the fast EMA")
        if self.squeeze_lookback < self.breakout_lookback:
            raise ValueError("squeeze lookback must be at least the breakout lookback")
        return self

    def to_strategy_config(self) -> dict:
        """Keyword arguments for :class:`app.strategies.EmaTrendConfig` only.

        The section now carries the parameters of *every* registered strategy, so a
        field a strategy does not declare is filtered out here rather than raising
        ``TypeError`` at construction. ``values()`` is the unfiltered view that
        ``build_strategy`` uses.
        """

        from app.strategies import EmaTrendConfig

        allowed = set(EmaTrendConfig.__dataclass_fields__)
        return {key: value for key, value in self.model_dump().items() if key in allowed}

    def values(self) -> dict:
        """Every parameter value this scope holds, whatever strategy reads it."""

        return self.model_dump()


class MarketDataSettings(BaseModel):
    provider: Literal["synthetic", "ctrader"] = text(
        "synthetic",
        label="Market-data provider",
        help_text="synthetic is a labelled simulation; ctrader needs approval and credentials in the environment.",
        options=("synthetic", "ctrader"),
    )
    history_bars: int = num(
        400,
        label="Historical bars",
        help_text="Bars requested for analysis and paper ticks.",
        minimum=200,
        maximum=5000,
        step=100,
        unit="bars",
    )
    max_data_age_multiple: float = num(
        3.0,
        label="Maximum bar age (multiples of timeframe)",
        help_text="A signal is refused when the newest closed bar is older than this.",
        minimum=1.0,
        maximum=12.0,
        step=0.5,
    )
    missing_candle_policy: Literal["report", "block"] = text(
        "report",
        label="Missing-candle policy",
        help_text="report keeps analysing and flags gaps; block refuses entries while a gap exists.",
        options=("report", "block"),
    )


class MarketUniverseSettings(BaseModel):
    """Autonomous market discovery: which instruments an engine may evaluate.

    In ``automatic`` mode the engine discovers the broker's symbols and ranks
    eligible instruments; in ``manual`` mode it evaluates only the account's
    configured symbols. Every value here is a *selection* policy — it can never
    widen a risk limit, which the risk gate still enforces on every order.
    """

    mode: Literal["automatic", "manual"] = text(
        "manual",
        label="Selection mode",
        help_text=(
            "automatic discovers and ranks every eligible instrument the broker "
            "offers; manual evaluates only the account's configured symbols."
        ),
        options=("automatic", "manual"),
    )
    asset_classes: list[str] = Field(
        default_factory=lambda: ["fx", "metal"],
        json_schema_extra={
            "label": "Permitted asset classes",
            "help": "Only these classes are eligible in automatic mode.",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
            "options": ["fx", "metal"],
        },
    )
    preferred_instruments: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "label": "Preferred instruments",
            "help": "These rank higher in automatic mode (a small score bonus).",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    excluded_instruments: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "label": "Excluded instruments",
            "help": "Never monitored or traded, even in automatic mode.",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    max_monitored: int = num(
        8,
        label="Maximum monitored instruments",
        help_text="Cap on how many instruments are evaluated each cycle.",
        minimum=1,
        maximum=50,
    )
    min_suitability_score: float = num(
        0.0,
        label="Minimum suitability score",
        help_text="0–1. Eligible instruments scoring below this are not monitored.",
        minimum=0.0,
        maximum=1.0,
        step=0.05,
    )
    max_spread_pips: float = num(
        2.0,
        label="Maximum spread (scan)",
        help_text="Instruments whose spread is wider than this are blocked while scanning.",
        minimum=0.1,
        maximum=20.0,
        step=0.1,
        unit="pips",
    )
    min_volatility_atr_pct: float = num(
        0.0,
        label="Minimum volatility (ATR %)",
        help_text="ATR as a percentage of price; below this an instrument is too quiet to monitor.",
        minimum=0.0,
        maximum=10.0,
        step=0.01,
        unit="%",
    )
    assessment_timeframe: str = text(
        "H1",
        label="Assessment timeframe",
        help_text="Timeframe used to assess volatility, activity and data quality.",
        options=("M5", "M15", "M30", "H1", "H4", "D1"),
    )
    reassess_seconds: int = num(
        300,
        label="Reassess interval",
        help_text="How often the universe is re-scanned and re-ranked.",
        minimum=10,
        maximum=3600,
        step=10,
        unit="s",
    )

    @field_validator("asset_classes")
    @classmethod
    def _valid_asset_classes(cls, value: list[str]) -> list[str]:
        allowed = ("fx", "metal")
        cleaned = [str(item).strip().lower() for item in value if str(item).strip()]
        unknown = [item for item in cleaned if item not in allowed]
        if unknown:
            raise ValueError(f"unknown asset class(es): {', '.join(unknown)}")
        if not cleaned:
            raise ValueError("at least one asset class is required")
        return sorted(set(cleaned))

    @field_validator("preferred_instruments", "excluded_instruments")
    @classmethod
    def _normalise_symbols(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip().upper() for item in value if item and item.strip()]
        return sorted(set(cleaned))


class StrategyIntelligenceSettings(BaseModel):
    """Autonomous strategy selection: which registered strategies may operate.

    In ``manual`` (the default) the account keeps the strategy it was configured
    with until an operator opts in; ``hybrid`` selects from the approved pool by
    market regime; ``automatic`` selects from every enabled strategy.
    These are *selection* policies — no value here can widen a risk limit.
    """

    mode: Literal["automatic", "manual", "hybrid"] = text(
        "manual",
        label="Strategy mode",
        help_text=(
            "manual: the account's configured strategy only (default). "
            "hybrid: the system selects from the approved pool by market regime. "
            "automatic: selects from every enabled strategy."
        ),
        options=("automatic", "manual", "hybrid"),
    )
    approved_strategies: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "label": "Approved strategy pool",
            "help": (
                "Strategy keys the system may choose from in hybrid/manual mode. "
                "In hybrid, empty means the whole enabled library (autonomous); in "
                "manual, empty falls back to the account's configured strategy."
            ),
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    disabled_strategies: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "label": "Disabled strategies",
            "help": "Never selected, in any mode.",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    min_confidence: float = num(
        0.35,
        label="Minimum signal confidence",
        help_text="A candidate signal scoring below this is rejected, never traded.",
        minimum=0.0,
        maximum=1.0,
        step=0.05,
    )
    require_regime_match: bool = flag(
        True,
        label="Require regime match",
        help_text=(
            "Only consider a strategy when the detected market regime is one it "
            "declares it suits. Turn off to widen selection (still risk-gated)."
        ),
    )
    allow_opposing_signals: bool = flag(
        False,
        label="Allow opposing signals",
        help_text=(
            "Off: opposing BUY/SELL from different strategies on the same bar is a "
            "safe rejection. On: the highest-confidence signal is still the only one sent."
        ),
    )

    @field_validator("approved_strategies", "disabled_strategies")
    @classmethod
    def _normalise_keys(cls, value: list[str]) -> list[str]:
        cleaned = [str(item).strip().lower() for item in value if str(item).strip()]
        return sorted(set(cleaned))


class SessionSettings(BaseModel):
    """Optional trading-session filter. Ships disabled, so behaviour is unchanged."""

    enforce: bool = flag(
        False,
        label="Enforce session filter",
        help_text="When off, signals are accepted at any hour (current behaviour).",
    )
    sessions: list[str] = Field(
        default_factory=lambda: ["sydney", "tokyo", "london", "new_york"],
        json_schema_extra={
            "label": "Allowed sessions",
            "help": "UTC windows: sydney 21–06, tokyo 00–09, london 07–16, new_york 12–21.",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
            "options": list(SESSION_NAMES),
        },
    )
    trading_days: list[int] = Field(
        default_factory=lambda: [0, 1, 2, 3, 4],
        json_schema_extra={
            "label": "Trading days",
            "help": "0 = Monday … 6 = Sunday.",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    window_start_utc: str = Field(
        "00:00",
        pattern=TIME_PATTERN,
        json_schema_extra={
            "label": "Window start (UTC)",
            "help": "Daily window start, HH:MM. Wraps past midnight when end < start.",
            "kind": "time",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    window_end_utc: str = Field(
        "23:59",
        pattern=TIME_PATTERN,
        json_schema_extra={
            "label": "Window end (UTC)",
            "help": "Daily window end, HH:MM.",
            "kind": "time",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )
    block_weekend: bool = flag(
        True,
        label="Block weekend entries",
        help_text="The FX market is closed; kept on by default.",
    )

    @field_validator("sessions")
    @classmethod
    def _valid_sessions(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip().lower() for item in value if item and item.strip()]
        unknown = [item for item in cleaned if item not in SESSION_NAMES]
        if unknown:
            raise ValueError(f"unknown session(s): {', '.join(unknown)}")
        if not cleaned:
            raise ValueError("at least one session must be allowed")
        return cleaned

    @field_validator("trading_days")
    @classmethod
    def _valid_days(cls, value: list[int]) -> list[int]:
        if not value:
            raise ValueError("at least one trading day is required")
        bad = [day for day in value if day < 0 or day > 6]
        if bad:
            raise ValueError(f"trading days must be 0–6, got {bad}")
        return sorted(set(int(day) for day in value))


class RoutingSettings(BaseModel):
    """Runtime routing preference. It can never widen deployment authority."""

    mode: Literal[
        "research_only",
        "mt5_only",
        "ctrader_only",
        "hybrid_mt5_primary",
        "hybrid_ctrader_primary",
    ] = text(
        "mt5_only",
        label="Routing mode",
        help_text=(
            "research_only submits nothing. hybrid_* still sends one order unless dual "
            "execution is enabled in the deployment (it is not)."
        ),
        options=(
            "research_only",
            "mt5_only",
            "ctrader_only",
            "hybrid_mt5_primary",
            "hybrid_ctrader_primary",
        ),
    )


class NotificationSettings(BaseModel):
    """What the server may send. The token stays in the environment."""

    enabled: bool = flag(
        True,
        label="Send notifications",
        help_text="Master switch for outbound monitoring messages (Telegram when configured).",
    )
    deliver_all: bool = flag(
        True,
        label="Deliver every event",
        help_text=(
            "On: every event the platform emits is sent — settings changes, credential "
            "writes, live-authorisation decisions and every failure — so nothing is "
            "silently filtered. Off: only the events selected below are sent. The "
            "durable event log records everything either way."
        ),
    )
    events: list[str] = Field(
        default_factory=lambda: [
            "bot_started",
            "bot_stopped",
            "market_data_failure",
            "broker_connection_failure",
            "signal_generated",
            "risk_rejected",
            "paper_trade_opened",
            "paper_trade_closed",
            "daily_summary",
            "drawdown_warning",
            "kill_switch",
            "system_exception",
            "notification_test",
            "engine_started",
            "engine_stopped",
            "engine_paused",
            "engine_error",
            "engine_policy_pause",
            "order_submitted",
            "order_rejected",
            "exposure_blocked",
            "mt5_connected",
            "mt5_disconnected",
            "mt5_demo_verified",
            "mt5_account_refused",
            "mt5_sync_failure",
            "mt5_market_data_unavailable",
            "settings_changed",
            "settings_reset",
            "config_rollback",
            "account_registered",
            "account_updated",
            "account_retired",
            "account_credentials_written",
            "account_credentials_cleared",
            "live_authorisation_granted",
            "live_authorisation_requested",
            "live_authorisation_revoked",
            "kill_switch_released",
            "quote_feed_started",
            "quote_feed_stopped",
            "deployment_secret_changed",
            "mt5_transport_changed",
            "auth_login_failed",
            "auth_account_locked",
            "backtest_completed",
        ],
        json_schema_extra={
            "label": "Events (when every event is off)",
            "help": "Only the selected events are delivered. Trading decisions never depend on delivery.",
            "kind": "list",
            "advanced": False,
            "requires_restart": False,
            "requires_reconnect": False,
        },
    )


class ExecutionSettings(BaseModel):
    """Runtime *restrictions* only. There is no field that enables anything."""

    paused: bool = flag(
        False,
        label="Pause order submission",
        help_text=(
            "A second, runtime kill switch: while on, the engine refuses every new order. "
            "It cannot enable execution that the deployment has not authorised."
        ),
    )


class RuntimeSettings(BaseModel):
    """The complete runtime-configurable document."""

    version: int = 1
    general: GeneralSettings = Field(default_factory=GeneralSettings)
    risk: RiskSettings = Field(default_factory=RiskSettings)
    strategy: StrategySettings = Field(default_factory=StrategySettings)
    strategy_intelligence: StrategyIntelligenceSettings = Field(
        default_factory=StrategyIntelligenceSettings
    )
    market_data: MarketDataSettings = Field(default_factory=MarketDataSettings)
    market_universe: MarketUniverseSettings = Field(default_factory=MarketUniverseSettings)
    sessions: SessionSettings = Field(default_factory=SessionSettings)
    routing: RoutingSettings = Field(default_factory=RoutingSettings)
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    #: Named ``restrictions`` rather than ``execution`` so the section URL never
    #: trips the API's forbidden-path guard for order/execution routes.
    restrictions: ExecutionSettings = Field(default_factory=ExecutionSettings)


SECTION_MODELS: dict[str, type[BaseModel]] = {
    "general": GeneralSettings,
    "risk": RiskSettings,
    "strategy": StrategySettings,
    "strategy_intelligence": StrategyIntelligenceSettings,
    "market_data": MarketDataSettings,
    "market_universe": MarketUniverseSettings,
    "sessions": SessionSettings,
    "routing": RoutingSettings,
    "notifications": NotificationSettings,
    "restrictions": ExecutionSettings,
}

SECTION_LABELS = {
    "general": "General settings",
    "risk": "Risk management",
    "strategy": "Strategy configuration",
    "strategy_intelligence": "Strategy intelligence",
    "market_data": "Market data",
    "market_universe": "Market universe",
    "sessions": "Trading sessions",
    "routing": "Broker routing",
    "notifications": "Notifications",
    "restrictions": "Execution permissions",
}


def _strategies_using(field: str) -> list[str]:
    """Which registered strategies declare ``field``.

    The console groups the strategy section by this, so a field that belongs to one
    strategy is not presented as if it tuned another. The import is local because
    the strategy package is a consumer of this module, not a dependency of it.
    """

    try:
        from app.strategies.registry import registry

        return [
            spec.key
            for spec in registry.specs()
            if field in spec.parameter_map
        ]
    except Exception:  # noqa: BLE001 - metadata must never break a settings read
        return []


def field_metadata(section: str) -> list[dict]:
    """Describe every editable field of ``section`` for the console."""

    model = SECTION_MODELS[section]
    rows: list[dict] = []
    for name, info in model.model_fields.items():
        extra = dict(info.json_schema_extra or {})
        rows.append(
            {
                "name": name,
                "key": f"{section}.{name}",
                "kind": extra.get("kind", "string"),
                "label": extra.get("label", name.replace("_", " ").title()),
                "help": extra.get("help", ""),
                "min": extra.get("min"),
                "max": extra.get("max"),
                "step": extra.get("step"),
                "strategies": _strategies_using(name) if section == "strategy" else [],
                "unit": extra.get("unit"),
                "options": extra.get("options"),
                "advanced": bool(extra.get("advanced", False)),
                "requires_restart": bool(extra.get("requires_restart", False)),
                "requires_reconnect": bool(extra.get("requires_reconnect", False)),
            }
        )
    return rows
