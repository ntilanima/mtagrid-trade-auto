"""Application configuration for MtaaGrid Auto.

Configuration is loaded from environment variables and an optional local
``.env`` file.  Unsafe configurations (live trading, order execution) are
rejected during validation, so the process cannot start in an unsafe state.

No secret is ever logged: credentials are held as ``SecretStr`` and the
logging layer additionally scrubs token-like values.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ALLOWED_TRADING_MODES = ("research", "paper", "live")
#: The only deployment environments in which a real-money order can exist
#: (Constitution AM-1 §1.4). A development laptop and a CI run are excluded on
#: purpose: the test suite must be able to assert live refusal.
LIVE_ENVIRONMENTS = ("staging", "production")


def looks_like_live_host(host: str) -> bool:
    """True when ``host`` looks like Spotware's live proxy.

    Local copy of the rule the broker layer applies, so ``app.config`` never
    imports the broker package (that would be a cycle). An empty host counts as
    live: an unset host is not a demo host.
    """

    value = (host or "").strip().lower()
    if not value:
        return True
    return value.startswith("live") or ".live." in value or value.startswith("live.")
ALLOWED_PROVIDERS = ("synthetic", "ctrader")
ALLOWED_ACCOUNT_CURRENCIES = ("USD", "KES")
ALLOWED_ROUTING_MODES = ("mt5_only", "ctrader_only", "hybrid")

#: Exact phrase required before the execution layer may touch a **live**
#: account.  It is compared in full: no prefix, no case folding and no
#: default value, so it cannot be satisfied by accident.
LIVE_ACKNOWLEDGEMENT_PHRASE = "I ACCEPT THE RISK OF REAL-MONEY LOSS"


class Settings(BaseSettings):
    """Validated runtime settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # --- application -------------------------------------------------
    app_name: str = "MtaaGrid Auto"
    app_version: str = "1.0.0"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    log_level: str = "INFO"
    log_json: bool = True

    # --- HTTP security -------------------------------------------------
    # Authentication is *off* only for a local development workstation.  A
    # staging or production environment refuses to boot without it (see
    # ``_environment_guard``), so a deployed instance can never be an
    # anonymous control surface.
    api_auth_enabled: bool = False
    #: Sent as ``X-API-Key`` (or ``Authorization: Bearer``).  Never logged:
    #: it is a ``SecretStr`` and the logging layer scrubs token-like values.
    api_key: SecretStr = SecretStr("")
    #: Optional previous key, for a rotation window.  Both are accepted while
    #: it is set; clear it once every client has been updated.
    api_key_previous: SecretStr = SecretStr("")
    api_key_min_length: int = 24
    #: Paths that never require the API key.  Health and readiness probes are
    #: deliberately public: they expose booleans only, never account data.
    #: ``/api/auth/status`` is public because the console has to know whether to
    #: draw a sign-in form *before* it holds any credential. It answers three
    #: booleans about the deployment's posture and nothing about a person.
    api_auth_public_paths: str = (
        "/,/dashboard,/console,/health,/healthz,/livez,/ready,/favicon.ico,/api/auth/status"
    )

    # --- user accounts (M1a) ------------------------------------------
    # Off by default: a missing value means "no user login exists", never "an
    # open login exists". The API key above keeps working either way, so turning
    # this on adds a second, narrower credential rather than replacing one.
    auth_users_enabled: bool = False
    #: HS256 signing secret for access tokens.  Required when users are enabled;
    #: the application refuses to boot without it.
    auth_jwt_secret: SecretStr = SecretStr("")
    #: Short, because this token is what an app carries around; refresh rotates.
    auth_access_token_seconds: int = 1800
    auth_refresh_token_days: int = 14
    #: Failed logins before the account locks, and for how long.
    auth_max_failed_logins: int = 8
    auth_lockout_minutes: int = 15
    # --- open registration + Telegram verification (M1b) --------------
    # Off by default. A public sign-up form on a trading control surface is a
    # deliberate decision, never an accident; a missing value means "no route".
    auth_registration_enabled: bool = False
    #: The role a self-registered account receives. Least authority by default:
    #: a verified stranger may read, never change anything.
    auth_registration_role: str = "viewer"
    #: Require a one-time Telegram code before a self-registered account may sign
    #: in. When on, a registration is unusable until the code is entered.
    auth_telegram_verification_enabled: bool = False
    #: Bot that carries verification codes. Falls back to TELEGRAM_BOT_TOKEN so a
    #: single bot can both monitor the platform and verify people.
    auth_telegram_bot_token: SecretStr = SecretStr("")
    auth_verification_code_ttl_seconds: int = 600
    auth_verification_max_attempts: int = 5
    auth_verification_resend_seconds: int = 60
    #: Require a Telegram one-time code on **every** login, not only once at
    #: registration. Off by default; it requires verification and a bot token.
    auth_telegram_login_required: bool = False
    #: Lifetime of a "link this chat" deep-link token.
    telegram_link_token_ttl_seconds: int = 900
    #: Public half of the auth surface: a client must be able to log in *or*
    #: register before it can present a token.
    auth_public_paths: str = (
        "/api/auth/login,/api/auth/refresh,/api/auth/register,"
        "/api/auth/verify-telegram,/api/auth/verification/resend,"
        "/api/auth/login/verify,/api/auth/telegram/link/start,"
        "/api/auth/telegram/link/status,/api/auth/password/forgot,"
        "/api/auth/password/reset,/api/auth/email/recover"
    )
    #: Per-client fixed-window rate limit.  ``0`` disables it (development);
    #: staging and production refuse to boot with it disabled.
    rate_limit_enabled: bool = True
    rate_limit_requests: int = 240
    rate_limit_window_seconds: int = 60
    #: Optional Redis URL for cross-worker rate limiting (SEC-2).  When set,
    #: the rate limiter uses Redis; otherwise it falls back to process-local.
    rate_limit_redis_url: str = ""
    #: Rate-limit backend: "auto" picks Redis when redis_url is set, otherwise
    #: process-local.  "redis" requires redis_url.  "local" forces process-local.
    rate_limit_backend: Literal["auto", "redis", "local"] = "auto"
    #: Requests larger than this are refused before the body is parsed.
    max_request_bytes: int = 1_048_576
    security_headers_enabled: bool = True
    #: Comma-separated exact origins.  A wildcard is refused outside
    #: development because the API is a control surface, not public data.
    cors_allowed_origins: str = ""
    #: Comma-separated ``Host`` allow-list (TrustedHostMiddleware).
    allowed_hosts: str = ""
    #: OpenAPI/Swagger.  Forced off in production: the schema is a map of the
    #: control surface and there is no reason to publish it.
    expose_docs: bool = True
    #: Off by default: ``X-Forwarded-For`` is only trusted behind a reverse
    #: proxy that overwrites it.
    trust_forwarded_headers: bool = False

    # --- persistence --------------------------------------------------
    database_url: str = "sqlite:///./mtaagrid_auto.db"

    # --- credential encryption ----------------------------------------
    # Account credentials (broker passwords, OAuth tokens) are encrypted at
    # rest with this key.  It lives only in the environment: a database
    # compromise must not yield a usable secret.  Generate one with
    #   python -m app.credentials.cipher --generate
    # and keep it out of version control.  ``_PREVIOUS`` supports a rotation
    # window: both keys decrypt, only the current one encrypts.
    credential_encryption_key: SecretStr = SecretStr("")
    credential_encryption_key_previous: SecretStr = SecretStr("")

    # --- tenancy ------------------------------------------------------
    #: Ownership partition for trading accounts. Until real users exist (M1.5),
    #: every request acts inside this one scope, which is what makes the
    #: isolation checks testable now: a lookup outside the scope is not found.
    owner_scope: str = "default"

    # --- safety -------------------------------------------------------
    #: ``live`` is representable since AM-2, but it is not a permission: it is a
    #: *label* that a deployment may only wear when the full live conjunction
    #: holds (``_live_requires_full_permission`` refuses to boot otherwise). An
    #: engine's own ability to trade is ``execution_mode`` on its account.
    trading_mode: Literal["research", "paper", "live"] = "paper"
    live_trading_enabled: bool = False
    execution_enabled: bool = False

    # --- instruments --------------------------------------------------
    default_symbol: str = "EURUSD"
    default_timeframe: str = "H1"
    symbols: str = "EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD,XAUUSD"
    timeframes: str = "M1,M5,M15,M30,H1,H4,D1"

    # --- account and risk ---------------------------------------------
    account_currency: Literal["USD", "KES"] = "USD"
    account_balance: float = Field(
        default=10_000.0,
        validation_alias=AliasChoices("ACCOUNT_BALANCE", "ACCOUNT_BALANCE_KES"),
    )
    #: Starting balance for simulated backtests.  Left unset it follows
    #: ``ACCOUNT_BALANCE`` so the two agree out of the box, but it can be set
    #: independently: the backtest ledger is simulated research and has no
    #: relationship to the stored paper account.
    backtest_starting_balance: float | None = None
    risk_per_trade_pct: float = 0.25
    daily_loss_limit_pct: float = 1.0
    #: Rolling ISO-week realised-loss limit, measured from the week's opening
    #: balance.  It is a second, slower circuit breaker behind the daily one.
    weekly_loss_limit_pct: float = 3.0
    #: Calendar-month realised-loss limit.  The slowest of the three horizon
    #: breakers (daily < weekly < monthly by validation).
    monthly_loss_limit_pct: float = 8.0
    #: Equity drawdown from the account high-water mark at which new orders
    #: stop.  Existing positions keep their protective management.
    max_drawdown_pct: float = 10.0
    #: Consecutive realised losses after which new entries are refused until
    #: the operator releases the block (or the next session day starts).
    max_consecutive_losses: int = 4
    max_daily_trades: int = 6
    max_open_positions: int = 3
    max_open_risk_pct: float = 1.0
    #: How many open positions may share the base or quote currency of a new
    #: signal.  EURUSD + GBPUSD + EURGBP are one USD/EUR/GBP cluster, not
    #: three independent bets.
    max_positions_per_currency: int = 2
    #: Positions allowed on the same instrument.  1 keeps the original
    #: one-per-symbol rule.
    max_positions_per_symbol: int = 1
    min_reward_risk: float = 1.5
    #: A stop tighter than this is noise around the entry, not a risk plan.  It
    #: is checked in pips before sizing so a tick-sized stop cannot pass just
    #: because the resulting lot count happens to be expressible.
    min_stop_pips: float = 3.0
    max_spread_pips: float = 2.0
    #: Estimated entry slippage allowed above the signal's reference price.  A
    #: plan priced far from the executable quote is a stale plan, not a fill.
    max_slippage_pips: float = 1.0
    #: Account leverage above which a new entry is refused.  The broker's own
    #: figure is used when it reports one; this is the ceiling, not a default.
    max_account_leverage: float = 100.0
    #: A signal is refused when its bar is older than
    #: ``max_data_age_multiple`` times the timeframe, so a stale feed can never
    #: produce a trade.  There is no "assume fresh" fallback.
    max_data_age_multiple: float = 3.0
    #: Maximum age of an executable quote handed to the risk gate.
    max_quote_age_minutes: float = 5.0
    #: Gross open notional (all positions, both directions) as a percentage of
    #: equity.  ``500`` means five times equity may be open at once.
    max_gross_exposure_pct: float = 500.0
    #: Notional allowed on one instrument, as a percentage of equity.
    max_symbol_exposure_pct: float = 200.0
    #: Notional allowed on one currency leg (base or quote), as a percentage of
    #: equity.  EURUSD + GBPUSD + EURGBP all consume EUR, GBP and USD.
    max_currency_exposure_pct: float = 300.0
    #: How engines are supervised. ``thread`` keeps every engine in the API
    #: process; ``process`` runs one child process per engine so a hard crash
    #: (segfault, OOM kill) takes down exactly one account. Changing this needs a
    #: restart, which is why it is a deployment setting and not a runtime field.
    engine_runner: Literal["thread", "process"] = "thread"
    #: The deployment's environment file. The admin transport change
    #: (`POST /api/deployment/mt5-transport`) edits this file, takes a timestamped
    #: backup first, and reports `restart_required` — it can never change a running
    #: process. Point it at the file a restart actually reads: the host's `.env`
    #: for a source install, `.env.production` for the compose file (which must then
    #: be mounted writable, or the change must be made with the CLI on the host).
    deployment_env_file: str = ".env"
    #: Seconds to wait for an engine child process to exit before it is killed.
    engine_process_stop_seconds: float = 10.0
    min_lot_size: float = 0.01
    lot_step: float = 0.01
    max_lot_size: float = 5.0
    contract_size: float = 100_000.0

    # Static conversion rates used for position sizing in account currency.
    # They are configuration, not live prices, and are documented as such.
    usd_jpy: float = 150.0
    usd_chf: float = 0.88
    usd_cad: float = 1.36
    usd_kes: float = 129.0

    # --- market data ---------------------------------------------------
    market_data_provider: Literal["synthetic", "ctrader"] = "synthetic"
    backtest_spread_pips: float = 1.0
    backtest_commission_per_lot: float = 3.5

    # --- paper execution simulation -----------------------------------
    #: Adverse slippage applied to every simulated fill, in pips.  Zero is a
    #: valid, explicitly configured assumption; it is never inferred from data.
    paper_slippage_pips: float = 0.0
    #: Simulated financing charged per lot per day (account currency).  A
    #: position held for part of a day is charged pro rata; the ledger records
    #: what it charged instead of hiding it inside P&L.
    paper_swap_per_lot_per_day: float = 0.0
    #: Leverage used for margin when the account row did not declare one.
    #: ``0`` on the account row would otherwise make margin undefined.
    paper_default_leverage: float = 100.0
    #: Free margin below this percentage of used margin refuses a new entry.
    paper_margin_call_level_pct: float = 100.0
    #: Free margin below this percentage triggers a forced liquidation.
    paper_stop_out_level_pct: float = 50.0
    #: Simulated order acknowledgement delay.  Recorded as latency on the
    #: order/fill rather than sleeping the engine thread.
    paper_execution_latency_ms: int = 0
    #: Whether a limit/stop order may fill in several parts.  Off by default:
    #: a partial fill that no liquidity model produced would be invented.
    paper_partial_fills: bool = False
    #: The largest single virtual deposit, withdrawal or adjustment a paper
    #: wallet accepts.  These are simulated funds, so the limit is a typo guard
    #: (a misplaced key press) rather than a payment-provider rule.
    paper_wallet_max_amount: float = 10_000_000.0

    # --- economic calendar (SCOUT / SKEPTIC event awareness) -----------
    #: ``fmp`` is the real feed (Financial Modeling Prep). ``synthetic`` is deterministic
    #: demo data, labelled as such. ``none`` disables event awareness without
    #: pretending the calendar was checked and found clear. A real provider with no key
    #: reports ``available=false``; it never substitutes synthetic rows.
    economic_events_provider: Literal["fmp", "synthetic", "none"] = "fmp"
    economic_events_api_key: SecretStr = SecretStr("")
    economic_events_base_url: str = (
        "https://financialmodelingprep.com/stable/economic-calendar"
    )
    economic_events_timeout_seconds: float = 8.0
    #: How long a fetched window is trusted. Also bounds retries during an outage.
    economic_events_cache_seconds: int = 900

    # --- cTrader (read-only data + a separately approved orders scope) --
    #: ``demo`` or ``live`` (AM-2). A live declaration needs a live host and the
    #: AM-1 conjunction; the host and the declaration must agree in both
    #: directions, which ``_live_requires_full_permission`` enforces.
    ctrader_client_id: str = ""
    ctrader_client_secret: SecretStr = SecretStr("")
    ctrader_access_token: SecretStr = SecretStr("")
    ctrader_refresh_token: SecretStr = SecretStr("")
    ctrader_account_id: str = ""
    ctrader_is_demo: bool = True
    ctrader_api_approved: bool = False
    ctrader_host: str = "demo.ctraderapi.com"
    #: The redirect URI registered for this application on the cTrader Open API
    #: portal (https://openapi.ctrader.com/apps).  Required for the OAuth code
    #: flow; it is not a secret.
    ctrader_oauth_redirect_uri: str = ""
    ctrader_port: int = 5035
    # Wire format for the read-only session.  Spotware serves length-prefixed
    # Protobuf on 5035 and JSON over a WebSocket on 5036; JSON sent to the
    # protobuf port is rejected, so "websocket" is the default.
    ctrader_transport_kind: Literal["websocket", "socket"] = "websocket"
    ctrader_ws_port: int = 5036
    ctrader_token_expires_at: datetime | None = None

    # Read-only network opt-in.  This is not an execution switch: the
    # transport can only authenticate and request historical trendbars.
    ctrader_transport_enabled: bool = False
    # Broker-specific symbol ids, e.g. "EURUSD=1,GBPUSD=2".
    ctrader_symbol_ids: str = ""
    # Some brokers add a suffix to the symbol name (e.g. "EURUSD.raw").
    ctrader_symbol_suffix: str = ""
    ctrader_rate_limit_per_second: float = 5.0
    ctrader_timeout_seconds: float = 15.0
    ctrader_max_retries: int = 2
    #: A proxy drops a silent connection, so the orders session sends
    #: ``ProtoHeartbeatEvent`` at this interval (Spotware recommends 10s).
    ctrader_heartbeat_seconds: float = 8.0

    # --- execution layer (explicit, off by default) --------------------
    # This is deliberately separate from EXECUTION_ENABLED above: that flag
    # guards the research platform and stays false forever.  These settings
    # govern the opt-in execution layer, which submits real broker orders.
    execution_layer_enabled: bool = False
    execution_environment: Literal["demo", "live"] = "demo"
    #: M1: the secret the execution authorisation is signed with. Optional — when it
    #: is absent the signing key derives from CREDENTIAL_ENCRYPTION_KEY and then
    #: AUTH_JWT_SECRET, so a deployment does not need a new secret to be safe, and an
    #: out-of-process executor only ever needs the public half.
    execution_authz_key: SecretStr = SecretStr("")
    #: M1: when true, *every* broker order must present a signed authorisation.
    #: A live order requires one regardless of this setting: the token is the only
    #: artefact that proves a component other than the submitter authorised this exact
    #: order, and demo orders are the rehearsal for that path.
    execution_authorisation_required: bool = False
    #: M7: when true, every engine cycle runs through the cycle supervisor — data,
    #: proposal, risk, portfolio, authorisation, execution — and the order carries a
    #: token the executor verifies. Off by default so enabling it is a deliberate act;
    #: an engine started without it uses the direct path, unchanged.
    supervised_cycles_enabled: bool = False
    #: M7: the deadline for one cycle stage. A stage that misses it refuses the cycle.
    cycle_stage_timeout_seconds: float = 5.0
    #: M5: judge bar staleness in the data guard as well as structurally. Off by
    #: default because it needs a reference clock, and enabling it on a feed whose
    #: bars are legitimately old (a backfill, a replay) would refuse every cycle.
    data_guard_staleness_enabled: bool = False
    #: M6: when true, supervised cycles also consult SCOUT, ANALYST and SKEPTIC. A
    #: SKEPTIC veto, agent error or agent timeout refuses the cycle before the risk
    #: gate, and a missing opinion is a refusal. Off by default so enabling it is a
    #: deliberate act; without a supervisor the agents have no stage to run on.
    agents_enabled: bool = False
    #: M6: the deadline for one agent run. A missed deadline is a refusal.
    agent_timeout_seconds: float = 5.0
    #: How long durable agent-run history is kept. Pruning is best-effort and never
    #: deletes a run that is still needed to explain a current decision; it only
    #: removes rows older than this window. Set to 0 to disable pruning.
    agent_runs_retention_days: int = 30



    # Must equal LIVE_ACKNOWLEDGEMENT_PHRASE before any live order.
    live_trading_acknowledgement: SecretStr = SecretStr("")
    broker_routing: Literal["mt5_only", "ctrader_only", "hybrid"] = "mt5_only"
    hybrid_primary: Literal["mt5", "ctrader"] = "mt5"
    # Sending the same signal to both brokers must be opted into explicitly.
    hybrid_dual_execution: bool = False

    # --- MT5 execution ------------------------------------------------
    # --- autotrade scheduler ------------------------------------------
    # Off by default. When on, one cycle runs per interval, and each cycle is
    # still gated by readiness (session, opt-in, routing, kill switch) -- an
    # enabled scheduler does not bypass a single check.
    autotrade_scheduler_enabled: bool = False
    #: Re-open the registered broker session at startup when the autotrade loop
    #: is enabled. Without this a restarted process leaves the scheduler ticking
    #: NOT_READY:IDLE until an operator presses Connect, which is not what
    #: "automation is enabled" means.
    autotrade_auto_connect: bool = True
    autotrade_interval_seconds: int = 60

    # True runs the simulated terminal: no Windows terminal is required and no
    # broker is contacted.  Set it to false to use the bridge or the native
    # Windows integration.
    mt5_simulated: bool = True
    # The connector itself.  Missing means disabled: no MT5 session can be
    # opened until an operator sets MT5_ENABLED=true deliberately.  A missing
    # setting must never mean "on".
    mt5_enabled: bool = False
    # Which broker environment a session may target.  "unset" is the default so
    # that an unconfigured deployment cannot accidentally inherit a demo
    # assumption: nothing is opened until MT5_ENVIRONMENT is explicitly "demo"
    # (or "live", which additionally needs MT5_LIVE_TRADING_ENABLED and the
    # AM-1 conjunction — see ``MT5ConnectionManager.refusal``).
    mt5_environment: Literal["demo", "live", "unset"] = "unset"
    # The connector's live half (AM-2).  "The environment says where to connect;
    # this flag says this connector may carry real money."  Turning it on alone
    # refuses to boot: it also needs MT5_ENVIRONMENT=live, MT5_SIMULATED=false
    # and the whole AM-1 conjunction, plus — on the Windows host —
    # MT5_BRIDGE_ALLOW_LIVE, and the account's own recorded authorisation.
    mt5_live_trading_enabled: bool = False
    mt5_connection_timeout: float = 30.0
    mt5_reconnect_enabled: bool = True
    mt5_heartbeat_interval: float = 15.0
    mt5_login: str = ""
    mt5_password: SecretStr = SecretStr("")
    mt5_server: str = ""
    mt5_terminal_path: str = ""
    # MQL5 Expert Advisor bridge (works where the Python package cannot).
    mt5_bridge_url: str = ""
    mt5_bridge_token: SecretStr = SecretStr("")
    mt5_symbol_suffix: str = ""
    mt5_magic: int = 770001
    mt5_deviation_points: int = 20
    mt5_timeout_seconds: float = 15.0
    mt5_max_retries: int = 2

    # --- cTrader execution --------------------------------------------
    # Needs a *separate* Spotware approval for the orders/positions scopes.
    ctrader_execution_enabled: bool = False
    # True runs a deterministic in-memory session (tests, paper rehearsal).
    # False opens the real orders-scope WebSocket session; it is never retried
    # on an ambiguous order failure.
    ctrader_execution_simulated: bool = True
    #: The signal-to-order driver.  This is the *only* switch that lets the
    #: autotrader submit a signal on its own; it is off by default and needs the
    #: orders scope, the API approval and an execution environment that matches
    #: the account to be true as well.  Enabling market data or account
    #: monitoring can never set it.
    #:
    #: AM-2: it is no longer demo-only.  ``CTRADER_AUTOTRADE_ENABLED`` is the
    #: honest name for the same switch; the ``_DEMO_`` spelling is kept as an
    #: alias so existing deployments keep working.  A live account needs the full
    #: live conjunction on top (see ``_execution_guard``).
    ctrader_demo_autotrade_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "CTRADER_AUTOTRADE_ENABLED", "CTRADER_DEMO_AUTOTRADE_ENABLED"
        ),
    )
    #: A manual ticket refuses a stop tighter than this.  A 1-pip stop is
    #: mathematically 0.14 lots inside a 0.25% budget, which is not what an
    #: operator typing "1" expects; the floor makes the size predictable.
    ctrader_demo_min_stop_pips: float = 5.0
    #: Hard ceiling on a single manual ticket, independent of the sizing maths.
    ctrader_demo_max_ticket_lots: float = 0.5

    # --- optional notifications (never required) -----------------------
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""
    #: The admin's own chat. Optional; when set, **every** message is also sent
    #: there, so an operator channel with a narrow event filter cannot hide a
    #: change or a failure from the person responsible for the deployment. It is a
    #: second recipient, not a second authority: a Telegram message places nothing.
    telegram_admin_chat_id: str = ""

    # --- validators ----------------------------------------------------
    @field_validator(
        "credential_encryption_key", "credential_encryption_key_previous"
    )
    @classmethod
    def _credential_key_shape(cls, value: SecretStr) -> SecretStr:
        """A configured key must be a real Fernet key (32 bytes, base64url).

        The check runs at start-up so a malformed key is a boot failure, not a
        surprise on the first credential write.
        """

        text = value.get_secret_value().strip()
        if not text:
            return value
        import base64
        import binascii

        try:
            decoded = base64.urlsafe_b64decode(text.encode("ascii"))
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise ValueError(
                "credential encryption keys must be URL-safe base64 "
                "(generate one with `python -m app.credentials.cipher --generate`)"
            ) from exc
        if len(decoded) != 32:
            raise ValueError(
                "a credential encryption key must decode to 32 bytes; "
                "generate one with `python -m app.credentials.cipher --generate`"
            )
        return value

    @field_validator("owner_scope")
    @classmethod
    def _owner_scope_shape(cls, value: str) -> str:
        text = (value or "").strip().lower()
        if not text or len(text) > 64:
            raise ValueError("owner_scope must be 1-64 characters")
        if not all(char.isalnum() or char in "-_." for char in text):
            raise ValueError("owner_scope may only contain letters, digits, '-', '_' and '.'")
        return text

    @field_validator("execution_enabled")
    @classmethod
    def _no_order_execution(cls, value: bool) -> bool:
        if value:
            raise ValueError(
                "EXECUTION_ENABLED is the retired research switch and is not the "
                "execution layer's permission; set EXECUTION_LAYER_ENABLED instead "
                "(and, for real money, LIVE_TRADING_ENABLED=true). "
                "Remove EXECUTION_ENABLED from the environment."
            )
        return value

    @field_validator("risk_per_trade_pct")
    @classmethod
    def _risk_per_trade_range(cls, value: float) -> float:
        if not 0 < value <= 5:
            raise ValueError("risk_per_trade_pct must be greater than 0 and at most 5")
        return value

    @field_validator("backtest_starting_balance")
    @classmethod
    def _backtest_balance_positive(cls, value: float | None) -> float | None:
        if value is not None and value <= 0:
            raise ValueError("backtest_starting_balance must be positive when set")
        return value

    @field_validator("daily_loss_limit_pct")
    @classmethod
    def _daily_loss_range(cls, value: float) -> float:
        if not 0 < value <= 20:
            raise ValueError("daily_loss_limit_pct must be greater than 0 and at most 20")
        return value

    @field_validator("max_open_risk_pct")
    @classmethod
    def _open_risk_range(cls, value: float) -> float:
        if not 0 < value <= 10:
            raise ValueError("max_open_risk_pct must be greater than 0 and at most 10")
        return value

    @field_validator("weekly_loss_limit_pct")
    @classmethod
    def _weekly_loss_range(cls, value: float) -> float:
        if not 0 < value <= 50:
            raise ValueError("weekly_loss_limit_pct must be greater than 0 and at most 50")
        return value

    @field_validator("max_drawdown_pct")
    @classmethod
    def _drawdown_range(cls, value: float) -> float:
        if not 0 < value <= 100:
            raise ValueError("max_drawdown_pct must be greater than 0 and at most 100")
        return value

    @field_validator("monthly_loss_limit_pct")
    @classmethod
    def _monthly_loss_range(cls, value: float) -> float:
        if not 0 < value <= 50:
            raise ValueError("monthly_loss_limit_pct must be greater than 0 and at most 50")
        return value

    @field_validator("max_positions_per_symbol")
    @classmethod
    def _per_symbol_range(cls, value: int) -> int:
        if not 1 <= value <= 10:
            raise ValueError("max_positions_per_symbol must be between 1 and 10")
        return value

    @field_validator("engine_process_stop_seconds")
    @classmethod
    def _process_stop_range(cls, value: float) -> float:
        if not 1 <= value <= 120:
            raise ValueError("engine_process_stop_seconds must be between 1 and 120")
        return value

    @field_validator(
        "max_gross_exposure_pct",
        "max_symbol_exposure_pct",
        "max_currency_exposure_pct",
    )
    @classmethod
    def _exposure_range(cls, value: float) -> float:
        # 0 would forbid every order and 1000 is already 10x leverage; anything
        # beyond that is a typo, not a policy.
        if not 0 < value <= 1000:
            raise ValueError("exposure limits must be greater than 0 and at most 1000")
        return value

    @field_validator("max_consecutive_losses", "max_positions_per_currency")
    @classmethod
    def _positive_streak(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be at least 1")
        return value

    @field_validator("max_data_age_multiple", "max_quote_age_minutes")
    @classmethod
    def _freshness_range(cls, value: float) -> float:
        if not 0 < value <= 1_440:
            raise ValueError("freshness thresholds must be greater than 0 and at most 1440")
        return value

    @field_validator("rate_limit_requests", "rate_limit_window_seconds", "max_request_bytes")
    @classmethod
    def _rate_limit_bounds(cls, value: int) -> int:
        if value < 0:
            raise ValueError("rate-limit values must not be negative")
        return value

    @field_validator("api_key_min_length")
    @classmethod
    def _api_key_min_length_range(cls, value: int) -> int:
        if value < 16:
            raise ValueError("api_key_min_length must be at least 16 characters")
        return value

    @field_validator("ctrader_rate_limit_per_second")
    @classmethod
    def _ctrader_rate_range(cls, value: float) -> float:
        if not 0 < value <= 50:
            raise ValueError("ctrader_rate_limit_per_second must be greater than 0 and at most 50")
        return value

    @field_validator("ctrader_timeout_seconds")
    @classmethod
    def _ctrader_timeout_range(cls, value: float) -> float:
        if not 1 <= value <= 120:
            raise ValueError("ctrader_timeout_seconds must be between 1 and 120")
        return value

    @field_validator("ctrader_ws_port", "ctrader_port")
    @classmethod
    def _ctrader_port_range(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("cTrader ports must be between 1 and 65535")
        return value

    @field_validator("ctrader_max_retries")
    @classmethod
    def _ctrader_retry_range(cls, value: int) -> int:
        if not 0 <= value <= 5:
            raise ValueError("ctrader_max_retries must be between 0 and 5")
        return value

    @field_validator("ctrader_heartbeat_seconds")
    @classmethod
    def _ctrader_heartbeat_range(cls, value: float) -> float:
        if not 1 <= value <= 20:
            raise ValueError(
                "ctrader_heartbeat_seconds must be between 1 and 20; a proxy "
                "drops a connection that stays silent for ~30s"
            )
        return value

    @field_validator("ctrader_demo_min_stop_pips")
    @classmethod
    def _ticket_min_stop(cls, value: float) -> float:
        if not 1 <= value <= 500:
            raise ValueError(
                "ctrader_demo_min_stop_pips must be between 1 and 500: a stop "
                "tighter than a few pips sizes a position far larger than the "
                "risk budget suggests"
            )
        return value

    @field_validator("ctrader_demo_max_ticket_lots")
    @classmethod
    def _ticket_max_lots(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("ctrader_demo_max_ticket_lots must be greater than 0")
        return value

    @field_validator("max_open_positions", "max_daily_trades")
    @classmethod
    def _positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be at least 1")
        return value

    @field_validator("min_lot_size", "lot_step", "max_lot_size")
    @classmethod
    def _lot_bounds(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("lot sizes must be positive")
        return value

    @model_validator(mode="after")
    def _lot_consistency(self) -> "Settings":
        if self.min_lot_size < self.lot_step:
            raise ValueError("min_lot_size must be at least lot_step")
        if self.max_lot_size < self.min_lot_size:
            raise ValueError("max_lot_size must be at least min_lot_size")
        return self

    @field_validator("mt5_timeout_seconds")
    @classmethod
    def _mt5_timeout_range(cls, value: float) -> float:
        if not 1 <= value <= 120:
            raise ValueError("mt5_timeout_seconds must be between 1 and 120")
        return value

    @field_validator("mt5_max_retries")
    @classmethod
    def _mt5_retry_range(cls, value: int) -> int:
        if not 0 <= value <= 5:
            raise ValueError("mt5_max_retries must be between 0 and 5")
        return value

    @field_validator("mt5_deviation_points")
    @classmethod
    def _mt5_deviation_range(cls, value: int) -> int:
        if not 0 <= value <= 200:
            raise ValueError("mt5_deviation_points must be between 0 and 200")
        return value

    @field_validator("mt5_magic")
    @classmethod
    def _mt5_magic_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("mt5_magic must be a positive integer")
        return value

    @field_validator("auth_jwt_secret")
    @classmethod
    def _auth_secret_shape(cls, value: SecretStr) -> SecretStr:
        text = value.get_secret_value().strip()
        if text and len(text) < 32:
            raise ValueError(
                "AUTH_JWT_SECRET must be at least 32 characters; generate one with "
                "python -c 'import secrets; print(secrets.token_urlsafe(48))'"
            )
        return value

    @field_validator("auth_registration_role")
    @classmethod
    def _registration_role_shape(cls, value: str) -> str:
        text = (value or "").strip().lower()
        if text not in ("viewer", "operator", "admin"):
            raise ValueError(
                "AUTH_REGISTRATION_ROLE must be viewer, operator or admin; a "
                "self-registered account defaults to the least authority"
            )
        return text

    @field_validator("auth_verification_code_ttl_seconds")
    @classmethod
    def _verification_ttl_range(cls, value: int) -> int:
        if not 60 <= int(value) <= 3600:
            raise ValueError(
                "AUTH_VERIFICATION_CODE_TTL_SECONDS must be between 60 and 3600: "
                "shorter is unusable, longer is a code that outlives its purpose"
            )
        return value

    @field_validator("auth_verification_max_attempts")
    @classmethod
    def _verification_attempts_range(cls, value: int) -> int:
        if not 1 <= int(value) <= 20:
            raise ValueError(
                "AUTH_VERIFICATION_MAX_ATTEMPTS must be between 1 and 20"
            )
        return value

    @field_validator("mt5_connection_timeout")
    @classmethod
    def _mt5_connection_timeout_range(cls, value: float) -> float:
        if not 1.0 <= float(value) <= 300.0:
            raise ValueError("mt5_connection_timeout must be between 1 and 300 seconds")
        return value

    @field_validator("mt5_heartbeat_interval")
    @classmethod
    def _mt5_heartbeat_range(cls, value: float) -> float:
        if not 1.0 <= float(value) <= 300.0:
            raise ValueError("mt5_heartbeat_interval must be between 1 and 300 seconds")
        return value

    @model_validator(mode="after")
    def _live_requires_full_permission(self) -> "Settings":
        """Live money is a conjunction, never a single flag (AM-1 §1.1).

        Enforced here, after every field is known, so the message names the
        condition that is actually missing instead of a generic refusal. A
        deployment that half-enables live still refuses to boot.
        """

        if self.live_trading_enabled:
            gaps = self.live_blocking_reasons
            if gaps:
                raise ValueError(
                    "LIVE_TRADING_ENABLED=true is refused: " + "; ".join(gaps)
                )

        # AM-2: the live *label* may not outrun the live *fact*.  A deployment
        # that says TRADING_MODE=live while any condition of the conjunction is
        # false would misreport itself in the header, the console and the safety
        # payload, so it refuses to boot instead.
        if self.trading_mode == "live":
            gaps = self.live_blocking_reasons
            if gaps:
                raise ValueError(
                    "TRADING_MODE=live is refused until every live condition "
                    "holds: " + "; ".join(gaps)
                )

        if self.mt5_live_trading_enabled:
            gaps: list[str] = []
            if not self.live_trading_permitted:
                gaps.append("live trading is not permitted by this deployment")
            if str(self.mt5_environment).strip().lower() != "live":
                gaps.append("MT5_ENVIRONMENT must be 'live'")
            if self.mt5_simulated:
                gaps.append(
                    "MT5_SIMULATED must be false: a live account needs a real terminal"
                )
            if gaps:
                raise ValueError(
                    "MT5_LIVE_TRADING_ENABLED=true is refused: " + "; ".join(gaps)
                )

        if not self.ctrader_is_demo:
            gaps = []
            if not self.live_trading_permitted:
                gaps.append("live trading is not permitted by this deployment")
            if self.ctrader_execution_simulated:
                gaps.append(
                    "CTRADER_EXECUTION_SIMULATED must be false: a live account "
                    "needs the real orders session"
                )
            if not looks_like_live_host(self.ctrader_host):
                gaps.append(
                    f"CTRADER_HOST={self.ctrader_host!r} is not a live host; a live "
                    "account needs the live proxy"
                )
            if gaps:
                raise ValueError(
                    "CTRADER_IS_DEMO=false is refused: " + "; ".join(gaps)
                )

        # The host and the declaration must agree in both directions. A live
        # declaration behind a demo proxy is checked above; a demo declaration
        # behind a live host is refused here. The execution environment is a
        # separate fact: a live MT5 deployment may still keep cTrader on demo.
        if self.ctrader_is_demo and looks_like_live_host(self.ctrader_host):
            raise ValueError(
                "CTRADER_IS_DEMO=true cannot use a live cTrader host; "
                f"CTRADER_HOST={self.ctrader_host!r}"
            )
        return self

    @model_validator(mode="after")
    def _mt5_live_flag_is_consistent(self) -> "Settings":
        """A live MT5 flag whose environment says demo is a contradiction."""

        if self.mt5_live_trading_enabled and self.mt5_environment == "demo":
            raise ValueError(
                "MT5_LIVE_TRADING_ENABLED=true contradicts MT5_ENVIRONMENT=demo"
            )
        return self

    @model_validator(mode="after")
    def _auth_guard(self) -> "Settings":
        """User login must fail closed: no secret means no login, not no signing."""

        if self.auth_users_enabled and not self.auth_jwt_secret.get_secret_value().strip():
            raise ValueError(
                "AUTH_USERS_ENABLED requires AUTH_JWT_SECRET: a login without a "
                "signing secret would issue tokens nobody can verify"
            )
        if self.auth_users_enabled and not self.api_auth_enabled:
            raise ValueError(
                "AUTH_USERS_ENABLED requires API_AUTH_ENABLED: user tokens are an "
                "additional gate, not a replacement for the deployment key"
            )
        if self.auth_registration_enabled and not self.user_login_available:
            raise ValueError(
                "AUTH_REGISTRATION_ENABLED requires AUTH_USERS_ENABLED and "
                "AUTH_JWT_SECRET: a sign-up form whose accounts cannot then sign "
                "in is a dead end"
            )
        if self.auth_telegram_verification_enabled and not self.verification_bot_token:
            raise ValueError(
                "AUTH_TELEGRAM_VERIFICATION_ENABLED requires a bot token "
                "(AUTH_TELEGRAM_BOT_TOKEN, or TELEGRAM_BOT_TOKEN as a fallback): "
                "a verification nobody can deliver locks every new account out"
            )
        if self.auth_telegram_login_required and not self.auth_telegram_verification_enabled:
            raise ValueError(
                "AUTH_TELEGRAM_LOGIN_REQUIRED requires AUTH_TELEGRAM_VERIFICATION_ENABLED: "
                "a login gate whose accounts were never linked to Telegram would "
                "lock everyone out"
            )
        if self.auth_telegram_login_required and not self.verification_bot_token:
            raise ValueError(
                "AUTH_TELEGRAM_LOGIN_REQUIRED requires a bot token to deliver the "
                "login code"
            )
        return self

    @model_validator(mode="after")
    def _execution_guard(self) -> "Settings":
        """Refuse a configuration that could reach a live account by accident."""

        if self.hybrid_dual_execution and self.broker_routing != "hybrid":
            raise ValueError(
                "hybrid_dual_execution requires broker_routing=hybrid; one signal "
                "is never sent to both brokers implicitly"
            )
        if self.autotrade_scheduler_enabled:
            if not (10 <= int(self.autotrade_interval_seconds) <= 3600):
                raise ValueError(
                    "AUTOTRADE_INTERVAL_SECONDS must be between 10 and 3600: a "
                    "tighter loop than ten seconds is a load problem on every "
                    "broker, and looser than an hour is not automation"
                )
            if not self.ctrader_demo_autotrade_enabled:
                raise ValueError(
                    "AUTOTRADE_SCHEDULER_ENABLED requires "
                    "CTRADER_DEMO_AUTOTRADE_ENABLED: the scheduler only decides "
                    "when a cycle runs, the opt-in decides whether it may trade"
                )

        if self.execution_environment == "live" and not self.execution_layer_enabled:
            raise ValueError(
                "execution_environment=live requires execution_layer_enabled=true"
            )
        if self.execution_environment == "live":
            acknowledgement = self.live_trading_acknowledgement.get_secret_value()
            if acknowledgement.strip() != LIVE_ACKNOWLEDGEMENT_PHRASE:
                raise ValueError(
                    "live execution requires LIVE_TRADING_ACKNOWLEDGEMENT to be "
                    "exactly the documented phrase"
                )
        if self.ctrader_execution_enabled and not self.ctrader_api_approved:
            raise ValueError(
                "ctrader_execution_enabled requires CTRADER_API_APPROVED=true: the "
                "orders scope needs its own approval"
            )
        if not self.ctrader_execution_simulated:
            if not self.ctrader_execution_enabled:
                raise ValueError(
                    "CTRADER_EXECUTION_SIMULATED=false opens the real orders-scope "
                    "session, so it also requires ctrader_execution_enabled=true"
                )
            if not self.ctrader_is_demo and not self.live_trading_permitted:
                raise ValueError(
                    "CTRADER_EXECUTION_SIMULATED=false is refused on a live account "
                    "until the deployment permits live trading (AM-1 §1.5): "
                    "LIVE_TRADING_ENABLED, EXECUTION_LAYER_ENABLED, "
                    "EXECUTION_ENVIRONMENT=live, the exact acknowledgement phrase, "
                    "an authenticated API and APP_ENV in staging/production"
                )
        if self.ctrader_demo_autotrade_enabled:
            # The signal-to-order driver has its own gate.  It can never be
            # switched on by approving market data or account monitoring.
            if not self.ctrader_execution_enabled:
                raise ValueError(
                    "CTRADER_AUTOTRADE_ENABLED requires "
                    "CTRADER_EXECUTION_ENABLED=true: the orders scope needs its "
                    "own approval"
                )
            if not self.ctrader_api_approved:
                raise ValueError(
                    "CTRADER_AUTOTRADE_ENABLED requires CTRADER_API_APPROVED=true"
                )
            # AM-2: the driver follows the account, not a hard-coded demo
            # assumption.  A demo account keeps the demo-only execution
            # environment; a live account additionally needs the conjunction,
            # which ``_live_requires_full_permission`` already enforces for
            # ``CTRADER_IS_DEMO=false`` but which is repeated here so the error
            # names the driver.
            if self.ctrader_is_demo:
                if self.execution_environment != "demo":
                    raise ValueError(
                        "CTRADER_AUTOTRADE_ENABLED on a demo account requires "
                        "EXECUTION_ENVIRONMENT=demo"
                    )
            else:
                if self.execution_environment != "live":
                    raise ValueError(
                        "CTRADER_AUTOTRADE_ENABLED on a live account requires "
                        "EXECUTION_ENVIRONMENT=live; a demo execution "
                        "environment cannot drive a real-money account"
                    )
                if not self.live_trading_permitted:
                    raise ValueError(
                        "CTRADER_AUTOTRADE_ENABLED on a live account requires the "
                        "full live conjunction: "
                        + "; ".join(self.live_blocking_reasons)
                    )
        return self

    @model_validator(mode="after")
    def _environment_guard(self) -> "Settings":
        """Refuse to boot a deployed environment that is not hardened.

        A local development or test process may run without authentication; a
        staging or production process may not.  This is the fail-closed half of
        the security model: a misconfigured deployment stops at start-up rather
        than serving an anonymous trading control surface.
        """

        if self.api_auth_enabled:
            key = self.api_key.get_secret_value()
            if len(key) < self.api_key_min_length:
                raise ValueError(
                    f"API_AUTH_ENABLED requires API_KEY of at least "
                    f"{self.api_key_min_length} characters"
                )
            previous = self.api_key_previous.get_secret_value()
            if previous and len(previous) < self.api_key_min_length:
                raise ValueError(
                    "API_KEY_PREVIOUS must meet the same minimum length as API_KEY"
                )
            if previous and previous == key:
                raise ValueError("API_KEY_PREVIOUS must differ from API_KEY")

        if self.app_env in ("staging", "production"):
            problems: list[str] = []
            if not self.api_auth_enabled:
                problems.append("API_AUTH_ENABLED must be true")
            if not self.api_key.get_secret_value():
                problems.append("API_KEY must be set")
            if not self.rate_limit_enabled:
                problems.append("RATE_LIMIT_ENABLED must be true")
            if not self.security_headers_enabled:
                problems.append("SECURITY_HEADERS_ENABLED must be true")
            if not self.allowed_hosts.strip():
                problems.append("ALLOWED_HOSTS must list the deployment host names")
            if self.database_url.startswith("sqlite"):
                problems.append(
                    "a deployed environment needs PostgreSQL "
                    "(DATABASE_URL=postgresql+psycopg://...)"
                )
            if not self.credential_encryption_key.get_secret_value().strip():
                problems.append(
                    "CREDENTIAL_ENCRYPTION_KEY must be set: account credentials "
                    "are encrypted at rest and cannot be stored without it"
                )
            if problems:
                raise ValueError(
                    f"APP_ENV={self.app_env} requires a hardened configuration: "
                    + "; ".join(problems)
                )

        if self.app_env != "development" and "*" in self.cors_origins:
            raise ValueError(
                "a wildcard CORS origin is only allowed in development; list the "
                "dashboard origin explicitly in CORS_ALLOWED_ORIGINS"
            )
        return self

    # --- convenience ---------------------------------------------------
    @property
    def symbol_list(self) -> list[str]:
        return [item.strip().upper() for item in self.symbols.split(",") if item.strip()]

    @property
    def timeframe_list(self) -> list[str]:
        return [item.strip().upper() for item in self.timeframes.split(",") if item.strip()]

    @property
    def paper_starting_balance(self) -> float:
        """Balance used when a simulated paper account is first created.

        It is the explicitly configured ``ACCOUNT_BALANCE`` (or its KES alias),
        never a literal in the ledger.  A per-account
        ``settings.paper_starting_balance`` can override it.
        """

        return float(self.account_balance)

    @property
    def resolved_backtest_starting_balance(self) -> float:
        """Balance a backtest starts from when the request does not override it.

        This is deliberately its own setting: a backtest is a simulated
        research run and must not silently inherit (or mutate) the paper
        account balance.
        """

        if self.backtest_starting_balance is not None:
            return float(self.backtest_starting_balance)
        return float(self.account_balance)

    @property
    def risk_budget_per_trade(self) -> float:
        """Maximum account-currency loss allowed for a single planned trade."""

        return round(float(self.account_balance) * self.risk_per_trade_pct / 100.0, 2)

    @property
    def live_blocking_reasons(self) -> list[str]:
        """Every AM-1 §1.1 condition that is currently false, in a stable order.

        An empty list means the deployment may place a real-money order (the
        account and the kill switch are checked at submission time, not here).
        This property never raises: callers decide whether a gap is a refusal or
        a report, which is what lets the same list drive validation, the API
        payload and the console.
        """

        gaps: list[str] = []
        if self.app_env not in LIVE_ENVIRONMENTS:
            gaps.append(
                f"APP_ENV must be one of {LIVE_ENVIRONMENTS} (is {self.app_env!r})"
            )
        if not self.live_trading_enabled:
            gaps.append("LIVE_TRADING_ENABLED must be true")
        if not self.execution_layer_enabled:
            gaps.append("EXECUTION_LAYER_ENABLED must be true")
        if self.execution_environment != "live":
            gaps.append("EXECUTION_ENVIRONMENT must be live")
        if not self.live_acknowledgement_ok:
            gaps.append(
                "LIVE_TRADING_ACKNOWLEDGEMENT must equal the documented phrase"
            )
        if not (self.api_auth_enabled and self.api_keys):
            gaps.append(
                "API_AUTH_ENABLED must be true with a key of legal length"
            )
        if self.execution_enabled:
            gaps.append(
                "EXECUTION_ENABLED must be false (retired research switch)"
            )
        if self.trading_mode not in ALLOWED_TRADING_MODES:
            gaps.append(f"TRADING_MODE must be one of {ALLOWED_TRADING_MODES}")
        return gaps

    @property
    def live_trading_permitted(self) -> bool:
        """The single live-money conjunction (Constitution Article 1.1).

        Implemented once and called by every gate: config validation, the
        authorisation layer, the broker adapters, the engine factory and the
        safety report. No layer may re-implement or weaken this list.
        """

        return not self.live_blocking_reasons

    @property
    def paper_live_conflict_reasons(self) -> list[str]:
        """A paper/research deployment must not carry a live execution environment.

        The live *label* (``TRADING_MODE``) and the live *environment*
        (``EXECUTION_ENVIRONMENT``) are separate settings, and until now only one
        direction was guarded: ``TRADING_MODE=live`` refuses to boot without the
        AM-1 conjunction. The reverse was not guarded at all, so a deployment could
        say ``TRADING_MODE=paper`` while carrying ``EXECUTION_ENVIRONMENT=live`` —
        which is exactly the contradiction found on this host. No execution path
        reads ``trading_mode``, so the label decided nothing and the environment
        decided everything: "paper" was a description, never a control.

        An empty list means the label and the environment agree. This property
        never raises, so the same list drives boot validation, ``is_safe`` and the
        API payload.
        """

        gaps: list[str] = []
        mode = (self.trading_mode or "").strip().lower()
        if mode in ("paper", "research") and self.execution_environment == "live":
            gaps.append(
                f"EXECUTION_ENVIRONMENT=live contradicts TRADING_MODE={mode}: a "
                "paper/research deployment must not hold a live execution "
                "environment (set EXECUTION_ENVIRONMENT=demo)"
            )
        return gaps

    @property
    def is_safe(self) -> bool:
        return (
            (not self.live_trading_enabled or self.live_trading_permitted)
            and not self.execution_enabled
            and self.trading_mode in ALLOWED_TRADING_MODES
            # A label that contradicts the execution environment is not safe, no
            # matter how complete the rest of the conjunction is.
            and not self.paper_live_conflict_reasons
            and (self.trading_mode != "live" or self.live_trading_permitted)
        )


    @property
    def analysis_mode_label(self) -> str:
        """The mode label a **simulated** record carries (Article 1.8).

        ``TRADING_MODE=live`` describes the deployment, not a paper run: a paper
        signal is still a paper signal, so the label falls back to ``paper``
        when the deployment is live rather than stamping simulated work as a
        broker fact.
        """

        return "paper" if self.trading_mode == "live" else self.trading_mode

    @property
    def ctrader_symbol_map(self) -> dict[str, int]:
        """Parse ``CTRADER_SYMBOL_IDS`` into ``{symbol: broker_id}``."""

        mapping: dict[str, int] = {}
        for chunk in self.ctrader_symbol_ids.split(","):
            entry = chunk.strip()
            if not entry:
                continue
            symbol, separator, raw_id = entry.partition("=")
            if not separator or not symbol.strip() or not raw_id.strip():
                raise ValueError(
                    f"entry {entry!r} must look like EURUSD=1 "
                    "(symbol=broker symbol id)"
                )
            try:
                symbol_id = int(raw_id.strip())
            except ValueError as exc:
                raise ValueError(f"entry {entry!r} has a non-numeric symbol id") from exc
            if symbol_id <= 0:
                raise ValueError(f"entry {entry!r} must use a positive symbol id")
            mapping[symbol.strip().upper()] = symbol_id
        return mapping

    @property
    def ctrader_credentials_present(self) -> bool:
        return bool(
            self.ctrader_client_id
            and self.ctrader_client_secret.get_secret_value()
            and self.ctrader_access_token.get_secret_value()
        )

    @property
    def live_acknowledgement_ok(self) -> bool:
        """True only for an exact match with the documented phrase."""

        return (
            self.live_trading_acknowledgement.get_secret_value().strip()
            == LIVE_ACKNOWLEDGEMENT_PHRASE
        )

    @property
    def execution_environment_value(self) -> str:
        return self.execution_environment

    @property
    def mt5_credentials_present(self) -> bool:
        return bool(
            self.mt5_login and self.mt5_password.get_secret_value() and self.mt5_server
        )

    @property
    def auth_public_path_set(self) -> frozenset[str]:
        """The auth endpoints a client may call before it holds a token."""

        return frozenset(
            item.strip() for item in self.auth_public_paths.split(",") if item.strip()
        )

    @property
    def user_login_available(self) -> bool:
        """True only when users are enabled *and* a signing secret exists."""

        return bool(
            self.auth_users_enabled
            and self.auth_jwt_secret.get_secret_value().strip()
        )

    @property
    def verification_bot_token(self) -> str:
        """The bot that carries verification codes, or empty when none is set.

        A dedicated token is preferred so the monitoring bot and the verification
        bot can be separated; ``TELEGRAM_BOT_TOKEN`` is the fallback so a single
        bot deployment needs no extra configuration.
        """

        return (
            self.auth_telegram_bot_token.get_secret_value().strip()
            or self.telegram_bot_token.get_secret_value().strip()
        )

    @property
    def telegram_verification_required(self) -> bool:
        """A code is required, and there is a bot that can deliver it."""

        return bool(
            self.auth_telegram_verification_enabled and self.verification_bot_token
        )

    @property
    def telegram_login_required(self) -> bool:
        """Every human login needs a Telegram code, and a bot can deliver it."""

        return bool(
            self.auth_telegram_login_required and self.verification_bot_token
        )

    @property
    def registration_available(self) -> bool:
        """Self-registration is on *and* the resulting account could sign in."""

        return bool(self.auth_registration_enabled and self.user_login_available)

    @property
    def password_reset_available(self) -> bool:
        """A reset code can be delivered: human login exists and a bot is set."""

        return bool(self.user_login_available and self.verification_bot_token)

    @property
    def mt5_connector_ready(self) -> bool:
        """Whether an MT5 session may be opened at all.

        Every condition must hold and a missing value is a refusal, never a
        default.  ``MT5_ENVIRONMENT`` must be the explicit string ``demo`` (or
        ``live`` with the AM-1 conjunction satisfied); an unset environment is
        *not* treated as demo, because "unset" and "demo" are different facts
        and only one of them is safe to act on.
        """

        enabled = bool(self.mt5_enabled)
        environment = str(self.mt5_environment).strip().lower()
        if environment == "demo":
            return bool(enabled and not self.mt5_live_trading_enabled)
        if environment == "live":
            return bool(
                enabled
                and self.mt5_live_trading_enabled
                and self.live_trading_permitted
            )
        return False

    @property
    def mt5_uses_real_terminal(self) -> bool:
        """True when a session must reach a real terminal (simulation off)."""

        return not bool(self.mt5_simulated)

    @property
    def credential_key_configured(self) -> bool:
        """Whether per-account credential storage is usable at all."""

        return bool(self.credential_encryption_key.get_secret_value().strip())

    # --- security helpers ---------------------------------------------
    @property
    def api_keys(self) -> tuple[str, ...]:
        """Every key accepted right now (current first, then rotation key)."""

        keys = [self.api_key.get_secret_value().strip()]
        previous = self.api_key_previous.get_secret_value().strip()
        if previous:
            keys.append(previous)
        return tuple(key for key in keys if key)

    @property
    def auth_required(self) -> bool:
        """Whether an ``/api`` request must carry a key."""

        return bool(self.api_auth_enabled and self.api_keys)

    @property
    def public_paths(self) -> frozenset[str]:
        return frozenset(
            path.strip() for path in self.api_auth_public_paths.split(",") if path.strip()
        )

    @property
    def cors_origins(self) -> list[str]:
        return [
            origin.strip()
            for origin in self.cors_allowed_origins.split(",")
            if origin.strip()
        ]

    @property
    def allowed_host_list(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]

    @property
    def docs_available(self) -> bool:
        """OpenAPI docs are never published by a production process."""

        return bool(self.expose_docs and self.app_env != "production")

    def max_bar_age_minutes(self, timeframe: str) -> float:
        """Oldest acceptable last-bar age for ``timeframe``.

        A closed H1 candle is at most two hours old in normal operation; three
        timeframe periods allows for a slow feed without ever accepting a bar
        that a stalled provider left behind.
        """

        from app.market_data.instruments import timeframe_minutes

        return float(timeframe_minutes(timeframe)) * float(self.max_data_age_multiple)

    @property
    def simulated_execution_only(self) -> bool:
        """True when no configured adapter can reach a real order book."""

        return bool(self.mt5_simulated and self.ctrader_execution_simulated)

    @property
    def risk_policy(self) -> dict:
        """Dashboard-safe summary of every enforced money limit."""

        return {
            "risk_per_trade_pct": self.risk_per_trade_pct,
            "daily_loss_limit_pct": self.daily_loss_limit_pct,
            "weekly_loss_limit_pct": self.weekly_loss_limit_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "max_consecutive_losses": self.max_consecutive_losses,
            "max_daily_trades": self.max_daily_trades,
            "max_open_positions": self.max_open_positions,
            "max_open_risk_pct": self.max_open_risk_pct,
            "max_gross_exposure_pct": self.max_gross_exposure_pct,
            "max_symbol_exposure_pct": self.max_symbol_exposure_pct,
            "max_currency_exposure_pct": self.max_currency_exposure_pct,
            "max_positions_per_currency": self.max_positions_per_currency,
            "max_positions_per_symbol": self.max_positions_per_symbol,
            "monthly_loss_limit_pct": self.monthly_loss_limit_pct,
            "min_reward_risk": self.min_reward_risk,
            "max_spread_pips": self.max_spread_pips,
            "max_data_age_multiple": self.max_data_age_multiple,
            "max_quote_age_minutes": self.max_quote_age_minutes,
            "min_lot_size": self.min_lot_size,
            "lot_step": self.lot_step,
            "max_lot_size": self.max_lot_size,
            "account_currency": self.account_currency,
        }


settings = Settings()
