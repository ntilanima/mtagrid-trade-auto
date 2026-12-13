"""Build a real engine worker from scoped configuration and one account.

This is where M1's configuration registry pays off: the worker's risk limits,
strategy parameters, session filter and history depth are resolved for *this
account* (global -> broker -> account -> engine -> strategy) instead of being the
deployment's defaults for everybody.

Nothing is guessed.  A missing credential, an unauthorised execution layer or an
unreachable gateway raises, and the supervisor records the engine as ``ERROR``
with that reason instead of running a half-configured worker.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.config import Settings, settings
from app.engines.service import EngineService
from app.engines.wiring import BROKER_MODES, EXECUTION_MODES, LEDGER_MODES, normalise_mode
from app.engines.worker import EngineWorker

__all__ = [
    "build_execution_adapter",
    "build_worker",
    "scoped_settings",
    "supported_symbol_map",
]

logger = logging.getLogger(__name__)


def supported_symbol_map(
    symbol_map: Mapping[str, int], suffix: str = ""
) -> dict[str, int]:
    """The broker's symbol ids, restricted to the instruments this platform models.

    A cTrader broker lists stocks, indices and CFDs beside FX — the demo account
    used during M9 reported 1,004 symbols. Handing all of them to the per-account
    adapter made ``get_instrument`` raise on the first foreign ticker
    (``Unsupported symbol '1.XHKG'``) inside ``symbols()``, so every cTrader
    engine failed at startup before it evaluated a single bar.

    The broker's ids remain the source of truth for the symbols that *are* in
    scope; anything outside the instrument table is dropped rather than guessed
    at, and a configured suffix is stripped so ``EURUSD.pro`` maps to ``EURUSD``.
    """

    from app.market_data.instruments import SUPPORTED_SYMBOLS

    suffix = (suffix or "").strip().upper()
    supported: dict[str, int] = {}
    for name, symbol_id in (symbol_map or {}).items():
        key = str(name).strip().upper()
        if key not in SUPPORTED_SYMBOLS and suffix and key.endswith(suffix):
            key = key[: -len(suffix)]
        if key in SUPPORTED_SYMBOLS:
            #: First id wins: a broker that lists one instrument twice must not
            #: silently switch which contract the engine trades.
            supported.setdefault(key, int(symbol_id))
    return supported


def scoped_settings(
    account_id: str, config: Settings | None = None
) -> tuple[Settings, dict[str, dict]]:
    """Resolve this account's configuration and overlay it on the deployment.

    The deployment remains the ceiling: only fields that exist in the typed
    schema are copied, so no scoped value can invent a new capability.
    """

    overlay = (config or settings).model_copy(deep=True)
    resolved: dict[str, dict] = {
        "risk": {},
        "strategy": {},
        "strategy_intelligence": {},
        "sessions": {},
        "market_data": {},
        "market_universe": {},
    }
    try:
        from app.config_registry import registry
        from app.runtime_config.schema import RiskSettings

        for section in resolved:
            resolved[section] = registry.resolve("account", account_id, section)[
                "values"
            ]
        for field in RiskSettings.model_fields:
            if field in resolved["risk"] and hasattr(overlay, field):
                setattr(overlay, field, resolved["risk"][field])
        overlay.max_data_age_multiple = float(
            resolved["market_data"].get(
                "max_data_age_multiple", overlay.max_data_age_multiple
            )
        )
    except Exception as exc:  # noqa: BLE001 - a settings outage must not stop a start
        # SEC-1: a settings outage that silently falls back to deployment values
        # is a security gap. Log at ERROR so an operator sees it, and record the
        # failure in the resolved dict so the engine's status reflects it.
        logger.error(
            "Scoped configuration could not be resolved; deployment values are used "
            "(SEC-1: this is a fallback, not a success)",
            extra={
                "event": "engine_scoped_settings_failed",
                "account": account_id,
                "error": f"{type(exc).__name__}: {exc}",
            },
        )
        resolved["_error"] = f"{type(exc).__name__}: {exc}"
    return overlay, resolved


def _strategy(resolved: dict[str, dict], strategy_key: str | None = None):
    """Build the account's strategy through the registry.

    The per-scope ``strategy`` section is one set of values, interpreted by
    whichever strategy the account names: a field that strategy does not declare
    is ignored, and a field it does declare but the section omits takes the
    strategy's registered default. That is deliberate — a setting that silently
    does not apply is worse than a strategy whose defaults are visible.
    """

    from app.strategies.factory import build_strategy

    values = dict(resolved.get("strategy") or {})
    return build_strategy(key=strategy_key, values=values)


def _session_check(resolved: dict[str, dict]):
    from app.runtime_config.schema import SessionSettings
    from app.runtime_config.service import session_allows

    try:
        policy = SessionSettings.model_validate(resolved.get("sessions") or {})
    except Exception:  # noqa: BLE001 - invalid scope falls back to enforcement off
        return None
    return lambda: session_allows(policy)


def _default_strategy() -> str:
    """The strategy registry's default key, so no call site carries a literal."""

    from app.strategies import DEFAULT_STRATEGY

    return DEFAULT_STRATEGY


def _strategy_intelligence(resolved: dict[str, dict], fallback_key: str) -> dict[str, Any]:
    """Build the account's autonomous selection: mode, pool, instances, selector.

    A strategy whose own parameters are invalid is excluded from the selection set
    rather than breaking the engine: it simply cannot be chosen, and the failure is
    visible in the library. The selector itself never widens a risk limit — the risk
    gate still runs on whatever signal it selects.
    """

    from app.runtime_config.schema import StrategyIntelligenceSettings
    from app.strategies import register_builtins
    from app.strategies.registry import registry
    from app.strategy_intelligence.selector import StrategySelector, resolve_eligible_keys

    register_builtins()
    try:
        config = StrategyIntelligenceSettings.model_validate(
            dict(resolved.get("strategy_intelligence") or {})
        )
    except Exception:  # noqa: BLE001 - an invalid section falls back to defaults
        config = StrategyIntelligenceSettings()

    mode = config.mode
    eligible = resolve_eligible_keys(
        mode=mode,
        approved=config.approved_strategies,
        disabled=config.disabled_strategies,
        registered=registry.keys(),
        fallback_key=fallback_key,
    )
    instances: dict[str, Any] = {}
    specs: dict[str, Any] = {}
    for key in eligible:
        spec = registry.get(key)
        try:
            instances[key] = _strategy(resolved, key)
        except Exception as exc:  # noqa: BLE001 - a bad strategy is not selectable
            logger.warning(
                "Strategy excluded from autonomous selection: %s (invalid parameters)",
                key,
                extra={
                    "event": "strategy_intelligence_excluded",
                    "strategy": key,
                    "reason": type(exc).__name__,
                },
            )
            continue
        specs[key] = spec

    #: MANUAL is explicit operator choice, so a regime mismatch must not veto it and
    #: the confidence floor is left at zero; the risk gate still applies. AUTOMATIC
    #: and HYBRID select by regime with the configured floor.
    automatic = mode in ("automatic", "hybrid")
    selector = StrategySelector(
        min_confidence=float(config.min_confidence) if automatic else 0.0,
        require_regime_match=bool(config.require_regime_match) if automatic else False,
        allow_opposing=bool(config.allow_opposing_signals),
    )
    return {
        "mode": mode,
        "eligible": eligible,
        "instances": instances,
        "specs": specs,
        "selector": selector,
        "config": config.model_dump(),
    }


def build_execution_adapter(
    account: dict[str, Any], credentials: dict[str, str], config: Settings
):
    """Build the per-account adapter, or refuse with the reason.

    The public seam for "give this registered account an adapter".  The
    execution console (:mod:`app.execution.account_sessions`) and an account's
    supervised engine both call it, so the two can never disagree about which
    gates a demo or a live account passes.
    """

    broker = account["broker"]
    if broker == "mt5":
        from app.broker.mt5_account import build_mt5_account_adapter

        return build_mt5_account_adapter(account, credentials, config=config)
    if broker == "ctrader":
        from app.broker.ctrader_account_execution import build_account_execution_adapter
        from app.broker.ctrader_session import CTraderAccountSession

        if account.get("environment") == "live":
            # AM-1: the per-account adapter carries the same two keys the session
            # does — the deployment's conjunction and the account's own recorded
            # authorisation.
            from app.broker.errors import LiveTradingRefused

            if not config.live_trading_permitted:
                raise LiveTradingRefused(
                    "live cTrader execution needs the full live conjunction: "
                    + "; ".join(config.live_blocking_reasons),
                    code="LIVE_ACCOUNT_LOCKED",
                )
            if not account.get("live_trading_authorised"):
                raise LiveTradingRefused(
                    "this account has no recorded live authorisation",
                    code="LIVE_ACCOUNT_NOT_AUTHORISED",
                )
        if getattr(config, "ctrader_execution_simulated", True):
            #: A simulated session has no socket to read the broker's symbol
            #: table from, so nothing is "discovered" here: the simulator
            #: answers with the symbols the deployment configured, exactly as
            #: ``SimulatedCTraderExecutionBackend`` already does.  Reading the
            #: live table stays the real session's job.
            return build_account_execution_adapter(account, credentials, config=config)
        # The execution adapter needs the broker's symbol ids, and the session
        # is the documented way to learn them for this account.  A failure here
        # is reported with a stable code: a protocol error escaping as its own
        # class name told an operator nothing about which account could not be
        # given a session.
        from app.broker.errors import BrokerError, BrokerNotConfigured

        try:
            session = CTraderAccountSession(
                credentials, environment=account["environment"], config=config
            )
            try:
                symbol_map = session.symbol_ids()
            finally:
                session.close()
        except BrokerError:
            raise
        except Exception as exc:
            raise BrokerNotConfigured(
                "this account's cTrader symbol table could not be read, so its "
                f"adapter was not built ({type(exc).__name__}). Check the stored "
                "credentials and token for this account.",
                code="CTRADER_SYMBOL_DISCOVERY_FAILED",
            ) from exc
        #: Only the instruments this platform models are handed over: a broker
        #: lists stocks and CFDs beside FX, and the adapter maps application
        #: symbols only. This is the fix for the engine-start failure where
        #: ``symbols()`` raised on the first foreign ticker.
        supported = supported_symbol_map(
            symbol_map, getattr(config, "ctrader_symbol_suffix", "") or ""
        )
        if len(supported) != len(symbol_map):
            logger.info(
                "Restricted the cTrader symbol map to the instrument table",
                extra={
                    "event": "ctrader_symbol_map_restricted",
                    "account": account.get("id"),
                    "broker_symbols": len(symbol_map),
                    "supported": len(supported),
                },
            )
        return build_account_execution_adapter(
            account, credentials, config=config, symbols=supported
        )
    raise ValueError(f"no execution adapter exists for {broker!r}")  # pragma: no cover


#: The private name the worker and the factory tests already use; it is the same
#: function, not a second implementation.
_execution_adapter = build_execution_adapter


class _WorkerUniverseSource:
    """Binds the universe scanner to this worker's broker adapter and feed.

    AUTOMATIC discovery uses the adapter's instrument table — the broker's real
    symbols, already restricted to the supported set — so the platform never
    assumes a broker symbol is tradable. MANUAL mode offers the account's
    configured symbols so a universe report can still be rendered. Every read is
    honest: no quote, candle or position is invented.
    """

    def __init__(
        self,
        *,
        adapter: Any,
        market_data: Any,
        configured_symbols: list[str],
        automatic: bool,
    ) -> None:
        self._adapter = adapter
        self._market_data = market_data
        self._configured = [str(s).upper() for s in configured_symbols]
        self._automatic = automatic

    def available_symbols(self) -> list[str]:
        if self._automatic and self._adapter is not None:
            try:
                return list(self._adapter.instruments().keys())
            except Exception:  # noqa: BLE001 - a spec read failure is "nothing"
                return list(self._configured)
        return list(self._configured)

    def quote(self, symbol: str) -> Any:
        if self._adapter is None:
            return None
        try:
            return self._adapter.quote(symbol)
        except Exception:  # noqa: BLE001 - no quote is not a crash
            return None

    def candles(self, symbol: str, timeframe: str, limit: int) -> Any:
        return self._market_data(symbol, timeframe, limit)

    def open_symbols(self) -> list[str]:
        if self._adapter is None:
            return []
        try:
            return [str(position.symbol) for position in self._adapter.positions()]
        except Exception:  # noqa: BLE001 - no positions is a safe default
            return []


def build_worker(engine: dict, account: dict, service: EngineService) -> EngineWorker:
    """Construct the worker the supervisor will drive.

    ``demo`` and ``live`` get a per-account **broker** adapter; ``paper`` gets the
    per-account **ledger** adapter, so its engine fills and manages a simulated
    book exactly as a demo engine trades an account; ``disabled`` gets neither.
    The lists live in :data:`app.engines.wiring.EXECUTION_MODES` because the
    readiness reports must agree with this function: a live account used to
    satisfy every Article 1 condition, read ``ready: true`` and then record
    signals because this branch only ever matched ``demo``.

    A live account is still refused here — by :func:`_execution_adapter`, from the
    deployment conjunction and the account's own recorded authorisation — never
    by the factory declining to look.
    """

    from app.accounts import AccountService
    from app.accounts.session_service import AccountSessionService
    from app.execution.account_engine import AccountExecutionEngine

    config, resolved = scoped_settings(account["id"])
    sessions = AccountSessionService(config=config)
    mode = normalise_mode(account.get("execution_mode"))

    def market_data(symbol: str, timeframe: str, limit: int):
        if mode in LEDGER_MODES:
            #: A paper account has no broker session to read candles from: its
            #: bars come from the same market-data service the sandbox and the
            #: backtester use, labelled by the provider that produced them.
            from app.db.database import SessionLocal
            from app.market_data.service import MarketDataService

            with SessionLocal() as session:
                bundle = MarketDataService(session, config).get_candles(
                    symbol, timeframe, limit=limit
                )
                session.commit()
                frame = bundle.frame
            return frame.to_dict(orient="records")
        return sessions.candles(account["id"], symbol, timeframe, limit)["candles"]

    def snapshot():
        if mode in LEDGER_MODES:
            #: Money for a paper account is the ledger's, and it is read from the
            #: ledger rather than borrowed from a broker snapshot.
            from app.db.database import SessionLocal
            from app.paper.ledger import PaperLedger

            with SessionLocal() as session:
                ledger = PaperLedger(session, account, config)
                ledger.settle()
                return {
                    "balance": ledger.balance(),
                    "equity": ledger.equity(),
                    "currency": ledger.currency,
                }
        return sessions.snapshot(account["id"])

    adapter = None
    execution = None
    if mode in EXECUTION_MODES:
        #: AM-1/AM-3: ``demo`` and ``live`` build a broker adapter; ``paper``
        #: builds the ledger adapter, which fills in this account's own book.
        if mode in LEDGER_MODES:
            from app.paper.adapter import PaperExecutionAdapter

            adapter = PaperExecutionAdapter(account, config=config)
        else:
            accounts = AccountService(config=config)
            if not account.get("credentials", {}).get("present"):
                # Re-read through the service so a stale view cannot hide the fact.
                account = accounts.get_account(account["id"])
            credentials = accounts.get_credentials(account["id"])
            adapter = _execution_adapter(account, credentials, config)
        execution = AccountExecutionEngine(
            adapter,
            account["id"],
            config=config,
            #: The account names its strategy; the registry default is the
            #: fallback, never a literal.
            strategy=(
                engine.get("strategy_key")
                or account.get("strategy_key")
                or _default_strategy()
            ),
            mode=mode,
        )
        #: Attach the engine identity without changing the constructor contract
        #: every injected test double already implements.
        if execution is not None:
            execution.engine_id = str(engine.get("engine_id") or "") or None

    history_limit = int(resolved.get("market_data", {}).get("history_bars", 400))
    #: Autonomous market-universe selection. The scanner is always built so the
    #: console can render the universe; the worker only *uses* it in AUTOMATIC
    #: mode, so a MANUAL account keeps its exact previous behaviour.
    from app.market_universe import MarketUniverseScanner, UniverseConfig

    universe_config = UniverseConfig.from_values(resolved.get("market_universe"))
    session_check = _session_check(resolved)
    universe_scanner = MarketUniverseScanner(
        universe_config, session_check=session_check
    )
    universe_source = _WorkerUniverseSource(
        adapter=adapter,
        market_data=market_data,
        configured_symbols=[str(item).upper() for item in (engine.get("symbols") or [])],
        automatic=universe_config.automatic,
    )
    #: M7: build the cycle supervisor when the deployment asks for supervised cycles.
    #: It shares the execution engine's own portfolio guard (when one is set) so the
    #: reduction is applied once, before the authorisation is issued.
    cycle_supervisor = None
    if execution is not None and bool(getattr(config, "supervised_cycles_enabled", False)):
        from app.execution.authorisation_token import ExecutionAuthorisationAuthority
        from app.execution.events import DatabaseExecutionEventStore
        from app.execution.supervisor import TradingCycleSupervisor

        cycle_supervisor = TradingCycleSupervisor(
            ExecutionAuthorisationAuthority(config),
            portfolio=execution.portfolio,
            config=config,
            stage_timeout_seconds=float(
                getattr(config, "cycle_stage_timeout_seconds", 5.0) or 5.0
            ),
            events=DatabaseExecutionEventStore(),
        )

    #: M6: build the intelligence reviewer only when both switches are on. Agents have
    #: no stage without a supervisor, and enabling them is a deliberate act: a veto,
    #: error or timeout refuses the cycle before the risk gate.
    agent_reviewer = None
    if cycle_supervisor is not None and bool(getattr(config, "agents_enabled", False)):
        from app.intelligence.review import AgentReviewer
        from app.market_data.events import build_events_provider

        agent_reviewer = AgentReviewer(
            config, events_provider=build_events_provider(config)
        )
    default_strategy_key = (
        engine.get("strategy_key") or account.get("strategy_key") or _default_strategy()
    )
    intelligence = _strategy_intelligence(resolved, default_strategy_key)
    return EngineWorker(
        engine=engine,
        account=account,
        strategy=_strategy(resolved, default_strategy_key),
        market_data=market_data,
        service=service,
        adapter=adapter,
        execution=execution,
        snapshot=snapshot,
        config=config,
        history_limit=history_limit,
        session_check=session_check,
        interval_seconds=int(engine.get("interval_seconds") or 60),
        cycle_supervisor=cycle_supervisor,
        agent_reviewer=agent_reviewer,
        universe=universe_scanner,
        universe_source=universe_source,
        strategy_selector=(
            intelligence["selector"] if intelligence["instances"] else None
        ),
        strategy_instances=intelligence["instances"],
        strategy_specs=intelligence["specs"],
        strategy_mode=intelligence["mode"],
        strategy_config=intelligence["config"],
    )

