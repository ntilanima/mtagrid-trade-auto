"""Read-only cTrader connection endpoints.

There is deliberately **no** order route in this module.  It exposes:

* the cached account snapshot (a GET never opens a connection),
* an explicit ``POST /api/ctrader/account/sync`` that reads the demo account,
* ``POST /api/ctrader/verify`` that additionally fetches genuine trendbars
  through the separate market-data channel,
* ``GET /api/ctrader/readiness`` that reports every demo-execution gate
  without authorising anything.

No response contains a token, a client secret, a password or a full account
id: the account is always masked by the account transport.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.serializers import resolve_instrument
from app.broker.ctrader import CTraderReadOnlyProvider
from app.broker.ctrader_account import get_account_monitor, safe_error
from app.broker.ctrader_execution import CTraderExecutionAdapter
from app.broker.errors import BrokerError
from app.config import settings
from app.db.database import get_db
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import DatabaseExecutionControl
from app.market_data.quality import quality_report
from app.market_data.service import MarketDataService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ctrader", tags=["ctrader"])

#: Result of the last explicit orders-session handshake.  It is deliberately
#: process-local and starts empty: readiness must not claim an orders session
#: works just because the configuration looks right.
_ORDERS_PROBE: dict | None = None


def reset_orders_probe() -> None:
    """Forget the last handshake.  Tests call this between cases."""

    global _ORDERS_PROBE
    _ORDERS_PROBE = None


def orders_probe() -> dict | None:
    return None if _ORDERS_PROBE is None else dict(_ORDERS_PROBE)


def _routing_includes_ctrader() -> bool:
    return settings.broker_routing in ("ctrader_only", "hybrid")


class CTraderVerifyRequest(BaseModel):
    symbol: str = Field(default="EURUSD", max_length=16)
    timeframe: str = Field(default="H1", max_length=8)
    limit: int = Field(default=5, ge=1, le=100)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _kill_switch() -> dict:
    try:
        record = DatabaseExecutionControl().load()
    except Exception as exc:  # fail closed
        return {
            "available": False,
            "halted": True,
            "reason": "CONTROL_STATE_UNAVAILABLE",
            "detail": type(exc).__name__,
        }
    return {
        "available": True,
        "halted": record.halted,
        "reason": record.halt_reason,
    }


@router.get("")
def ctrader_status(db: Session = Depends(get_db)) -> dict:
    """Cached account state, feed state and execution authorisation."""

    return {
        "account": get_account_monitor().snapshot(),
        "market_data": MarketDataService(db, settings).health(),
        "execution": ExecutionAuthorisation.from_settings(settings).describe(),
        "generated_at": _now(),
    }


@router.get("/account")
def ctrader_account() -> dict:
    """The last verified snapshot; this GET never opens a connection."""

    return get_account_monitor().snapshot()


@router.post("/account/sync")
def ctrader_account_sync() -> dict:
    """Open the read-only account session and read trader + asset list."""

    return get_account_monitor().refresh()


def _build_registered_handshake_adapter():
    """The probe's adapter, for a **registered** cTrader account.

    The handshake reads the broker's own trader/symbol/reconcile state, which
    means it needs an account. That account comes from the registry, never from
    ``CTRADER_ACCOUNT_ID`` in the environment: this is the same rule the
    Automated Trading console follows (CONSTITUTION Article 2.6), and the
    reason a Settings screen can no longer report a funded account the operator
    never added.
    """

    from app.execution import account_sessions

    session = account_sessions.resolve("ctrader", config=settings)
    return account_sessions.build_adapter(session, config=settings), session.describe()


@router.post("/handshake")
def ctrader_handshake() -> dict:
    """Prove the **orders** session works without sending an order.

    It authenticates, reads the trader, the broker's symbol spec, a reconcile
    snapshot and (when positions exist) the unrealized P&L.  Nothing here can
    create, amend or close anything: the only payload types involved are the
    read half of the session's allow-list.  The result is cached so readiness
    reflects an observed handshake rather than a configuration guess.
    """

    global _ORDERS_PROBE
    authorisation = ExecutionAuthorisation.from_settings(settings)
    if not authorisation.permits_broker("ctrader"):
        _ORDERS_PROBE = {
            "ok": False,
            "code": authorisation.deny_reason("ctrader"),
            "message": "cTrader order submission is not authorised in this process",
            "orders_submitted": 0,
            "generated_at": _now(),
        }
        return dict(_ORDERS_PROBE)

    try:
        adapter, identity = _build_registered_handshake_adapter()
    except BrokerError as exc:
        _ORDERS_PROBE = {
            "ok": False,
            "code": exc.code,
            "message": str(exc),
            "orders_submitted": 0,
            "generated_at": _now(),
        }
        return dict(_ORDERS_PROBE)

    try:
        info = adapter.connect()
        positions = adapter.positions()
        instruments = adapter.instruments()
        result = {
            "ok": True,
            "account": info.to_public_dict(),
            #: Which registered account this probe authenticated as. A session is
            #: never opened from the deployment environment (Article 2.6).
            "registered_account": identity,
            "equity_source": info.equity_source,
            "positions": len(positions),
            "pending_orders": len(adapter.pending_orders()),
            "instruments": sorted(instruments),
            "orders_submitted": 0,
            "generated_at": _now(),
        }
    except BrokerError as exc:
        result = {
            "ok": False,
            "code": exc.code,
            "message": str(exc),
            "orders_submitted": 0,
            "generated_at": _now(),
        }
    except Exception as exc:  # never leak a provider error to the dashboard
        result = {
            "ok": False,
            "code": type(exc).__name__,
            "message": safe_error(exc, settings)["message"],
            "orders_submitted": 0,
            "generated_at": _now(),
        }
    finally:
        try:
            adapter.disconnect()
        except Exception:  # pragma: no cover - best effort teardown
            logger.warning(
                "cTrader handshake teardown failed", extra={"event": "ctrader_teardown"}
            )

    _ORDERS_PROBE = result
    return dict(result)


@router.post("/verify")
def ctrader_verify(payload: CTraderVerifyRequest) -> dict:
    """Verify the demo account and a genuine trendbar read, independently."""

    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    monitor = get_account_monitor()
    account = monitor.refresh()

    market: dict
    try:
        if settings.market_data_provider != "ctrader":
            raise RuntimeError(
                "MARKET_DATA_PROVIDER is not 'ctrader'; no genuine feed is configured"
            )
        provider = CTraderReadOnlyProvider(settings)
    except Exception as exc:
        market = {
            "ok": False,
            "provider": settings.market_data_provider,
            "error": safe_error(exc, settings),
        }
    else:
        try:
            frame = provider.fetch_candles(
                symbol, timeframe, limit=int(payload.limit)
            )
            quality = quality_report(frame, timeframe)
            last_at = quality.get("end")
            age_minutes: float | None = None
            if last_at:
                last = datetime.fromisoformat(str(last_at))
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                age_minutes = round(
                    (datetime.now(timezone.utc) - last).total_seconds() / 60.0, 1
                )
            limit_minutes = settings.max_bar_age_minutes(timeframe)
            market = {
                "ok": True,
                "provider": provider.name,
                "source": str(frame["source"].iloc[0]),
                "is_synthetic": False,
                "symbol": symbol,
                "timeframe": timeframe,
                "rows": int(len(frame)),
                "first_candle_at": quality.get("start"),
                "last_candle_at": last_at,
                "age_minutes": age_minutes,
                "max_age_minutes": limit_minutes,
                "fresh": bool(age_minutes is not None and age_minutes <= limit_minutes),
                "closed_candles_only": True,
                "quality": quality,
                "error": None,
            }
        except Exception as exc:
            market = {
                "ok": False,
                "provider": provider.name,
                "symbol": symbol,
                "timeframe": timeframe,
                "error": safe_error(exc, settings),
            }
        finally:
            provider.close()

    return {
        "account": account,
        "market_data": market,
        "execution_enabled": False,
        "orders_submitted": 0,
        "generated_at": _now(),
    }


@router.get("/readiness")
def ctrader_readiness() -> dict:
    """Every gate that must be true before a demo order could ever be sent.

    This is a report, not a switch.  ``ready`` is false in this build and no
    endpoint here can change that: the orders-scope approval, the execution
    flag and (when equity is unavailable) a verified equity value are all
    absent.
    """

    monitor = get_account_monitor()
    account = monitor.snapshot()
    authorisation = ExecutionAuthorisation.from_settings(settings)
    kill_switch = _kill_switch()
    risk_ok = (
        0 < settings.risk_per_trade_pct <= 1
        and 0 < settings.daily_loss_limit_pct <= 2
        and settings.max_positions_per_symbol >= 1
        and settings.min_reward_risk >= 1
        and settings.max_spread_pips > 0
    )
    probe = orders_probe() or {}
    handshake_account = probe.get("account") if probe.get("ok") else None
    # A successful orders-session handshake is a stronger read than the cached
    # account monitor: it authenticated the same demo account on the socket the
    # execution layer actually uses, so its figures win when both exist.
    source = handshake_account if isinstance(handshake_account, dict) else account
    account_source = "orders-session" if isinstance(handshake_account, dict) else (
        "account-monitor" if account.get("verified") else "none"
    )
    gates = {
        "ctrader_is_demo": bool(settings.ctrader_is_demo),
        "api_approved": bool(settings.ctrader_api_approved),
        "orders_scope_approved": bool(settings.ctrader_execution_enabled),
        "execution_layer_enabled": bool(settings.execution_layer_enabled),
        "demo_environment": settings.execution_environment == "demo",
        "real_execution_backend": not bool(settings.ctrader_execution_simulated),
        "authorisation_permits_ctrader": authorisation.permits_broker("ctrader"),
        # Routing decides which adapter the engine would actually use: with
        # mt5_only, cTrader can never receive a signal no matter how many other
        # gates are green.
        "routing_includes_ctrader": _routing_includes_ctrader(),
        "account_verified": bool(handshake_account) or bool(account.get("verified")),
        "balance_verified": source.get("balance") is not None,
        "currency_verified": source.get("currency") is not None,
        "equity_verified": source.get("equity") is not None,
        # A configuration check is not a connection check: this is true only
        # after POST /api/ctrader/handshake authenticated the orders session.
        "orders_session_verified": bool(probe.get("ok")),
        "kill_switch_available": bool(kill_switch.get("available")),
        "kill_switch_released": not bool(kill_switch.get("halted")),
        "risk_limits_conservative": risk_ok,
        # The signal-to-order driver has its own opt-in; it is off by default and
        # is never implied by market data or account monitoring.
        "autotrade_enabled": bool(settings.ctrader_demo_autotrade_enabled),
    }
    reasons = [name for name, ok in gates.items() if not ok]
    return {
        "ready": not reasons,
        "gates": gates,
        "blocking": reasons,
        "account": account,
        "account_source": account_source,
        "orders_session": orders_probe(),
        "kill_switch": kill_switch,
        "risk": {
            "risk_per_trade_pct": settings.risk_per_trade_pct,
            "daily_loss_limit_pct": settings.daily_loss_limit_pct,
            "max_positions_per_symbol": settings.max_positions_per_symbol,
            "min_reward_risk": settings.min_reward_risk,
            "max_spread_pips": settings.max_spread_pips,
            "mandatory_stop_loss": True,
        },
        "notice": (
            "Demo execution is not authorised by this build. Every gate above is "
            "re-checked by the execution layer, and an order additionally needs "
            "POST /api/ctrader/handshake to have succeeded and the separate "
            "CTRADER_DEMO_AUTOTRADE_ENABLED opt-in, which is off by default."
        ),
        "generated_at": _now(),
    }
