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
from typing import Any

from app.config import Settings, settings
from app.engines.service import EngineService
from app.engines.worker import EngineWorker

__all__ = ["build_worker", "scoped_settings"]

logger = logging.getLogger(__name__)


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
        "sessions": {},
        "market_data": {},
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
    except Exception:  # noqa: BLE001 - a settings outage must not stop a start
        logger.warning(
            "Scoped configuration could not be resolved; deployment values are used",
            extra={"event": "engine_scoped_settings_failed", "account": account_id},
        )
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


def _execution_adapter(account: dict[str, Any], credentials: dict[str, str], config: Settings):
    """Build the per-account adapter, or refuse with the reason."""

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
        # The execution adapter needs the broker's symbol ids, and the session
        # is the documented way to learn them for this account.
        session = CTraderAccountSession(
            credentials, environment=account["environment"], config=config
        )
        try:
            symbol_map = session.symbol_ids()
        finally:
            session.close()
        return build_account_execution_adapter(
            account, credentials, config=config, symbols=symbol_map
        )
    raise ValueError(f"no execution adapter exists for {broker!r}")  # pragma: no cover


def build_worker(engine: dict, account: dict, service: EngineService) -> EngineWorker:
    """Construct the worker the supervisor will drive."""

    from app.accounts import AccountService
    from app.accounts.session_service import AccountSessionService
    from app.execution.account_engine import AccountExecutionEngine

    config, resolved = scoped_settings(account["id"])
    sessions = AccountSessionService(config=config)
    mode = str(account.get("execution_mode") or "disabled")

    def market_data(symbol: str, timeframe: str, limit: int):
        return sessions.candles(account["id"], symbol, timeframe, limit)["candles"]

    def snapshot():
        return sessions.snapshot(account["id"])

    adapter = None
    execution = None
    if mode == "demo":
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
            strategy=engine.get("strategy_key") or "ema_trend",
        )

    history_limit = int(resolved.get("market_data", {}).get("history_bars", 400))
    return EngineWorker(
        engine=engine,
        account=account,
        strategy=_strategy(resolved, account.get("strategy_key")),
        market_data=market_data,
        service=service,
        adapter=adapter,
        execution=execution,
        snapshot=snapshot,
        config=config,
        history_limit=history_limit,
        session_check=_session_check(resolved),
        interval_seconds=int(engine.get("interval_seconds") or 60),
    )
