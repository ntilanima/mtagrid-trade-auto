"""Read models for the Live Trading Room.

One account at a time, assembled from the account's own ledger or broker session
and from the durable event stream. Nothing here invents a price, a position or a
decision: a missing broker reading is ``None`` with an error string, and an
untouched account has empty lists, not sample rows.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.accounts import AccountService
from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import ExecutionRecord, LiveEventRecord
from app.execution.history import orders_for_account
from app.live.events import latest_events
from app.market_data.instruments import (
    get_instrument,
    normalise_symbol,
    normalise_timeframe,
    timeframe_minutes,
)
from app.market_data.storage import load_candles
from app.risk.sizing import quote_to_account_rate

__all__ = [
    "LiveRoomError",
    "account_snapshot",
    "monitored_account_ids",
    "monitored_accounts",
    "resolve_account",
]

logger = logging.getLogger(__name__)


class LiveRoomError(RuntimeError):
    def __init__(
        self, message: str, *, code: str = "LIVE_ROOM_REFUSED", status_code: int = 404
    ):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _number(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _account_type(account: Mapping[str, Any]) -> str:
    if account.get("is_paper") or account.get("execution_mode") == "paper":
        return "PAPER"
    broker = str(account.get("broker") or "").lower()
    if broker == "mt5":
        return "MT5 DEMO"
    if broker == "ctrader":
        return "cTRADER DEMO"
    return str(account.get("broker") or "UNKNOWN").upper()


def _is_monitored(account: Mapping[str, Any]) -> bool:
    """Only paper and broker demo accounts appear in the room."""

    if account.get("is_paper") or account.get("execution_mode") == "paper":
        return True
    return (
        str(account.get("environment") or "").lower() == "demo"
        and str(account.get("broker") or "").lower() in ("mt5", "ctrader")
    )


def monitored_accounts() -> list[dict[str, Any]]:
    """The accounts the selector offers, with their engine row attached."""

    rows: list[dict[str, Any]] = []
    for account in AccountService().list_accounts():
        if not _is_monitored(account):
            continue
        paper = account.get("paper") or {}
        engine = account.get("engine") or {}
        rows.append(
            {
                "id": account["id"],
                "name": account["name"],
                "broker": account["broker"],
                "environment": account["environment"],
                "execution_mode": account["execution_mode"],
                "account_type": _account_type(account),
                "currency": account["currency"],
                "leverage": account.get("leverage"),
                "owner_scope": account.get("owner_scope"),
                "status": account.get("status"),
                "is_enabled": account.get("is_enabled"),
                "is_paper": bool(account.get("is_paper")),
                "engine": {
                    "engine_id": engine.get("engine_id"),
                    "state": engine.get("state"),
                    "desired_state": engine.get("desired_state"),
                    "heartbeat_at": engine.get("heartbeat_at"),
                    "last_market_data_at": engine.get("last_market_data_at"),
                    "last_execution_at": engine.get("last_execution_at"),
                    "error_state": engine.get("error_state"),
                }
                if engine
                else None,
                "balance": paper.get("balance")
                if paper
                else account.get("last_balance"),
                "equity": paper.get("equity")
                if paper
                else account.get("last_equity"),
                "open_positions": paper.get("open_positions") if paper else None,
            }
        )
    return rows


def monitored_account_ids(scope: str | None = None) -> list[str]:
    rows = monitored_accounts()
    if scope:
        wanted = scope.strip().lower()
        rows = [
            row
            for row in rows
            if str(row.get("owner_scope") or "").strip().lower() == wanted
        ]
    return [row["id"] for row in rows]


def _authorised_account(account_id: str, config: Settings) -> dict[str, Any]:
    try:
        account = AccountService(config=config).get_account(account_id)
    except Exception as exc:  # noqa: BLE001 - a missing account is a refusal
        raise LiveRoomError(
            f"no trading account {account_id!r}",
            code="ACCOUNT_NOT_FOUND",
            status_code=404,
        ) from exc
    if not _is_monitored(account):
        raise LiveRoomError(
            "this account is not a paper or broker demo account; the live room does "
            "not monitor it",
            code="ACCOUNT_NOT_MONITORED",
            status_code=403,
        )
    expected = str(config.owner_scope or "default").strip().lower()
    actual = str(account.get("owner_scope") or "").strip().lower()
    if actual and actual != expected:
        raise LiveRoomError(
            f"no trading account {account_id!r}",
            code="ACCOUNT_NOT_FOUND",
            status_code=404,
        )
    return account


def resolve_account(
    account_id: str, *, config: Settings | None = None
) -> dict[str, Any]:
    """Public wrapper: resolve one account within the room's scope or refuse."""

    return _authorised_account(account_id, config or settings)


def _engine_view(account: Mapping[str, Any]) -> dict[str, Any]:
    engine = dict(account.get("engine") or {})
    engine_id = engine.get("engine_id")
    if engine_id:
        try:
            from app.engines.service import EngineService

            fresh = EngineService(owner_scope=settings.owner_scope).get(engine_id)
            engine.update({key: value for key, value in fresh.items() if key != "account"})
        except Exception:  # noqa: BLE001 - a registry read is not a precondition
            pass
    engine["live"] = False
    if engine_id:
        try:
            from app.engines.supervisor import supervisor

            engine["live"] = bool(supervisor.live(engine_id))
        except Exception:  # noqa: BLE001 - a supervisor view is not a precondition
            engine["live"] = False
    return engine


def _paper_book(account: Mapping[str, Any], config: Settings) -> dict[str, Any]:
    from app.paper.wallet import PaperWallet

    with SessionLocal() as session:
        wallet = PaperWallet(session, account, config)
        summary = wallet.summary(settle=True)
        positions = wallet.positions()
        performance = wallet.performance()
        trades = wallet.trades(limit=100)
        reconciliation = wallet.reconcile()
    return {
        "summary": summary,
        "positions": positions,
        "performance": performance,
        "trades": trades,
        "reconciliation": reconciliation,
        "errors": {},
    }


def _broker_book(account: Mapping[str, Any], config: Settings) -> dict[str, Any]:
    """Broker demo truth, or an explicit error. Never a guessed balance."""

    from app.accounts.session_service import AccountSessionService

    result: dict[str, Any] = {
        "summary": {},
        "positions": [],
        "performance": {},
        "trades": [],
        "reconciliation": {},
        "errors": {},
    }
    service = AccountSessionService(config=config)
    try:
        snapshot = service.snapshot(account["id"])
    except Exception as exc:  # noqa: BLE001
        result["errors"]["snapshot"] = {
            "code": getattr(exc, "code", type(exc).__name__),
            "message": str(exc),
        }
        snapshot = {}
    result["summary"] = dict(snapshot or {})
    try:
        deal_payload = service.deals(account["id"], days=7)
        result["deals"] = list(deal_payload.get("deals") or [])
    except Exception as exc:  # noqa: BLE001 - a missing history is a state
        result["errors"]["deals"] = {
            "code": getattr(exc, "code", type(exc).__name__),
            "message": str(exc),
        }
        result["deals"] = []
    if snapshot and "positions" in snapshot:
        result["positions"] = list(snapshot.get("positions") or [])
        result["pending_orders"] = list(snapshot.get("pending_orders") or [])
        return result
    try:
        book = service.positions(account["id"])
        result["positions"] = list(book.get("positions") or [])
        result["pending_orders"] = list(book.get("pending_orders") or [])
    except Exception as exc:  # noqa: BLE001
        result["errors"]["positions"] = {
            "code": getattr(exc, "code", type(exc).__name__),
            "message": str(exc),
        }
    return result



def _holding_seconds(opened_at: Any) -> float | None:
    if not opened_at:
        return None
    try:
        moment = datetime.fromisoformat(str(opened_at))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - moment).total_seconds())


def _risk_amount(position: Mapping[str, Any]) -> float | None:
    try:
        symbol = normalise_symbol(str(position.get("symbol") or ""))
        entry = float(position.get("entry_price"))
        stop = float(position.get("stop_price"))
        volume = float(position.get("volume") or position.get("lots") or 0.0)
    except (TypeError, ValueError):
        return None
    if not stop or not entry or not volume:
        return None
    instrument = get_instrument(symbol)
    conversion = quote_to_account_rate(symbol, settings)
    return round(
        abs(entry - stop) * volume * float(instrument.contract_size) * float(conversion),
        2,
    )


def _notional(position: Mapping[str, Any], price: float | None) -> float | None:
    try:
        symbol = normalise_symbol(str(position.get("symbol") or ""))
        volume = float(position.get("volume") or position.get("lots") or 0.0)
        reference = float(price or position.get("entry_price") or 0.0)
    except (TypeError, ValueError):
        return None
    if not reference or not volume:
        return None
    instrument = get_instrument(symbol)
    conversion = quote_to_account_rate(symbol, settings)
    return round(
        volume * float(instrument.contract_size) * reference * float(conversion), 2
    )


def _normalise_positions(
    account: Mapping[str, Any],
    raw_positions: list[Mapping[str, Any]],
    *,
    quotes: Mapping[str, float],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in raw_positions:
        symbol = str(item.get("symbol") or "").upper()
        price = quotes.get(symbol)
        current = item.get("current_price") or item.get("mark_price") or price
        rows.append(
            {
                "position_id": str(
                    item.get("position_id")
                    or item.get("id")
                    or item.get("broker_order_id")
                    or ""
                ),
                "symbol": symbol,
                "side": str(item.get("side") or item.get("direction") or "").upper(),
                "strategy": item.get("strategy") or account.get("strategy_key") or "",
                "account_id": account.get("id"),
                "account_name": account.get("name"),
                "account_type": _account_type(account),
                "entry_price": _number(item.get("entry_price")),
                "current_price": _number(current),
                "stop_price": _number(item.get("stop_price")),
                "target_price": _number(item.get("target_price")),
                "volume": _number(item.get("volume") or item.get("lots")),
                "unrealised_pnl": _number(
                    item.get("unrealised_pnl")
                    if item.get("unrealised_pnl") is not None
                    else item.get("profit")
                ),
                "current_risk": _risk_amount(item),
                "holding_seconds": _holding_seconds(item.get("opened_at")),
                "last_update": _iso(datetime.now(UTC)),
                "status": str(item.get("status") or "OPEN").upper(),
                "timeframe": item.get("timeframe"),
                "margin_used": _number(item.get("margin_used")),
            }
        )
    return rows



def _market_monitor(
    account: Mapping[str, Any],
    engine: Mapping[str, Any],
    session: Session,
    config: Settings,
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Prices with provenance, never a bar close presented as a live quote."""

    from app.market_data.quotes import quotes as quote_feed

    feed = quote_feed.snapshot()
    live_quotes = feed.get("quotes") or {}
    symbols = list(engine.get("symbols") or account.get("symbols") or [])
    timeframes = list(engine.get("timeframes") or account.get("timeframes") or [])
    #: The monitor shows one bar series per instrument. Prefer H1: it is the
    #: account's default decision horizon and its close age is meaningful. The
    #: old choice (the first configured timeframe) was usually M1, which showed
    #: a 1-minute freshness threshold and made an H1 signal look unrelated.
    preferred = "H1" if "H1" in [str(tf).upper() for tf in timeframes] else None
    timeframe = preferred or (
        str(timeframes[0]).upper() if timeframes else config.default_timeframe
    )
    timeframe = normalise_timeframe(timeframe)
    threshold = float(timeframe_minutes(timeframe))
    latest_scan = next(
        (event for event in events if event["event_type"] == "MARKET_SCAN_COMPLETED"),
        None,
    )
    latest_by_symbol: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        symbol = str(event.get("symbol") or "")
        if not symbol:
            continue
        latest_by_symbol.setdefault((event["event_type"], symbol), event)
    quotes: dict[str, float] = {}
    rows: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    for raw_symbol in symbols[:40]:
        try:
            symbol = normalise_symbol(str(raw_symbol))
        except Exception:  # noqa: BLE001 - an unsupported symbol is reported, not guessed
            continue
        frame = load_candles(session, symbol, timeframe, limit=2)
        condition = latest_by_symbol.get(("MARKET_CONDITION_DETECTED", symbol))
        selected = latest_by_symbol.get(("STRATEGY_SELECTED", symbol))
        signal = latest_by_symbol.get(("SIGNAL_GENERATED", symbol))
        rejected = latest_by_symbol.get(("SIGNAL_REJECTED", symbol))
        detail = (condition or {}).get("detail") or {}
        regime = detail.get("regime") or detail.get("market_regime")
        if isinstance(regime, Mapping):
            regime = regime.get("primary")
        strategies: list[str] = []
        if selected:
            selected_detail = selected.get("detail") or {}
            strategy = selected_detail.get("strategy") or selected_detail.get("key")
            if strategy:
                strategies.append(str(strategy))
        opportunity = "IDLE"
        if signal:
            opportunity = "SIGNAL"
        if rejected:
            opportunity = "REJECTED"
        analysis = [item for item in (condition, selected, signal, rejected) if item]

        if frame.empty:
            rows.append(
                {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "price": None,
                    "bid": None,
                    "ask": None,
                    "spread_pips": None,
                    "regime": regime,
                    "strategies": strategies,
                    "suitability": detail.get("suitability") or detail.get("score"),
                    "last_scan_at": latest_scan.get("occurred_at")
                    if latest_scan
                    else None,
                    "data_source": "unavailable",
                    "data_class": "unavailable",
                    "data_freshness": "no stored candle",
                    "is_stale": None,
                    "is_synthetic": None,
                    "source_timestamp": None,
                    "bar_close_at": None,
                    "received_at": None,
                    "quote_at": None,
                    "source_age_minutes": None,
                    "bar_close_age_minutes": None,
                    "received_age_minutes": None,
                    "freshness_threshold_minutes": threshold,
                    "stale_reason": "no stored candle for this instrument",
                    "price_basis": "unavailable",
                    "opportunity": "NO_DATA",
                    "analysis": analysis,
                }
            )
            continue

        bar = frame.iloc[-1]
        close = float(bar["close"])
        instrument = get_instrument(symbol)
        half = float(config.backtest_spread_pips) * instrument.pip_size / 2.0
        stamp = bar["timestamp"]
        opened = stamp.to_pydatetime() if hasattr(stamp, "to_pydatetime") else stamp
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=UTC)
        bar_close = opened + timedelta(minutes=timeframe_minutes(timeframe))
        received = bar.get("ingested_at")
        if hasattr(received, "to_pydatetime"):
            received = received.to_pydatetime()
        if isinstance(received, datetime) and received.tzinfo is None:
            received = received.replace(tzinfo=UTC)
        source_age = max(0.0, (now - opened).total_seconds() / 60.0)
        close_age = max(0.0, (now - bar_close).total_seconds() / 60.0)
        received_age = (
            max(0.0, (now - received).total_seconds() / 60.0)
            if isinstance(received, datetime)
            else None
        )
        live = live_quotes.get(symbol)
        if live and not live.get("stale"):
            bid = float(live["bid"])
            ask = float(live["ask"])
            price = round((bid + ask) / 2.0, 6)
            quote_at = datetime.fromtimestamp(float(live["at"]), tz=UTC).isoformat()
            data_class = "live"
            data_source = f"quote feed ({feed.get('broker') or 'broker'})"
            stale = False
            stale_reason = ""
            freshness = f"live quote {float(live['age_seconds']):.1f}s old"
            price_basis = "broker bid/ask"
        else:
            bid = round(close - half, 6)
            ask = round(close + half, 6)
            price = round(close, 6)
            quote_at = None
            data_class = "simulated" if bool(bar.get("is_synthetic")) else "historical"
            data_source = str(bar.get("source") or "stored")
            stale = close_age > threshold
            stale_reason = (
                f"newest closed {timeframe} bar is {close_age:.0f} min old "
                f"(limit {threshold:.0f})"
                if stale
                else ""
            )
            freshness = f"closed {close_age:.0f} min ago"
            if received_age is not None:
                freshness += f" · received {received_age:.0f} min ago"
            price_basis = "last closed bar close ± configured spread"
        quotes[symbol] = price
        rows.append(
            {
                "symbol": symbol,
                "timeframe": timeframe,
                "price": price,
                "bid": bid,
                "ask": ask,
                "spread_pips": round((ask - bid) / instrument.pip_size, 2),
                "regime": regime,
                "strategies": strategies,
                "suitability": detail.get("suitability") or detail.get("score"),
                "last_scan_at": latest_scan.get("occurred_at") if latest_scan else None,
                "data_source": data_source,
                "data_class": data_class,
                "data_freshness": freshness,
                "is_stale": bool(stale),
                "is_synthetic": bool(bar.get("is_synthetic")),
                "source_timestamp": opened.isoformat(),
                "bar_close_at": bar_close.isoformat(),
                "received_at": received.isoformat()
                if isinstance(received, datetime)
                else None,
                "quote_at": quote_at,
                "source_age_minutes": round(source_age, 1),
                "bar_close_age_minutes": round(close_age, 1),
                "received_age_minutes": None
                if received_age is None
                else round(received_age, 1),
                "freshness_threshold_minutes": threshold,
                "stale_reason": stale_reason,
                "price_basis": price_basis,
                "opportunity": opportunity,
                "analysis": analysis,
            }
        )
    return rows, quotes



def _deal_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 1e11:
            number /= 1000.0
        try:
            return datetime.fromtimestamp(number, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _broker_performance(
    account_id: str,
    session: Session,
    deals: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Realised results from the broker's deals, or the local execution ledger."""

    values: list[float] = []
    daily = 0.0
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    source = "execution ledger"
    note = (
        "Positions this application closed, using the money the broker reported. "
        "Manually placed deals and deposits are not included."
    )
    if deals is not None:
        source = "broker deals (7 days)"
        note = "Closed deals the broker reported for the last seven days."
        for deal in deals:
            if not deal.get("closed"):
                continue
            profit = _number(deal.get("profit"))
            if profit is None:
                continue
            net = profit + float(_number(deal.get("commission")) or 0.0)
            net += float(_number(deal.get("swap")) or 0.0)
            values.append(round(net, 2))
            moment = _deal_time(deal.get("time"))
            if moment is not None and moment >= start:
                daily += net
    else:
        rows = list(
            session.execute(
                select(ExecutionRecord)
                .where(
                    ExecutionRecord.account_id == account_id,
                    ExecutionRecord.profit.is_not(None),
                )
                .order_by(ExecutionRecord.updated_at.asc())
            ).scalars()
        )
        for row in rows:
            net = float(row.profit or 0.0) + float(row.commission or 0.0)
            net += float(row.swap or 0.0)
            values.append(net)
            updated = row.updated_at
            if updated is not None and (
                updated if updated.tzinfo else updated.replace(tzinfo=UTC)
            ) >= start:
                daily += net
    wins = [value for value in values if value > 0]
    losses = [value for value in values if value < 0]
    running = peak = worst = 0.0
    for value in values:
        running += value
        peak = max(peak, running)
        worst = max(worst, peak - running)
    return {
        "source": source,
        "balance": None,
        "equity": None,
        "floating_pnl": None,
        "realised_pnl": round(sum(values), 2) if deals is not None else (
            round(sum(values), 2) if values else None
        ),
        "daily_pnl": round(daily, 2) if deals is not None else (
            round(daily, 2) if values else None
        ),
        "total_trades": len(values),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate_pct": round(100.0 * len(wins) / len(values), 2) if values else None,
        "profit_factor": round(sum(wins) / abs(sum(losses)), 3) if losses else None,
        "max_drawdown": round(worst, 2) if values else (0.0 if deals is not None else None),
        "exposure": None,
        "note": note,
    }


def _paper_performance(book: Mapping[str, Any], summary: Mapping[str, Any]) -> dict[str, Any]:
    metrics = ((book.get("performance") or {}).get("metrics")) or {}
    return {
        "source": "paper ledger",
        "balance": summary.get("balance"),
        "equity": summary.get("equity"),
        "floating_pnl": summary.get("floating_pnl"),
        "realised_pnl": summary.get("realised_pnl"),
        "daily_pnl": summary.get("daily_pnl"),
        "total_trades": metrics.get("total_trades", 0),
        "winning_trades": metrics.get("winning_trades", 0),
        "losing_trades": metrics.get("losing_trades", 0),
        "win_rate_pct": metrics.get("win_rate_pct"),
        "profit_factor": metrics.get("profit_factor"),
        "max_drawdown": metrics.get("max_drawdown"),
        "exposure": None,
        "note": metrics.get("note")
        or "Simulated results only. Past performance does not predict future returns.",
    }


_AGENT_ROLES = ("SCOUT", "ANALYST", "SKEPTIC", "RISK", "EXECUTOR", "LOGGER")


def _event_role(event: Mapping[str, Any]) -> str | None:
    """Which panel this event belongs to, independent of who emitted it.

    RISK_APPROVED is emitted by the engine worker, not by a separate RISK
    process. Mapping by ``source`` made the RISK panel empty while the stream
    showed its approval. The event type is the durable answer.
    """

    event_type = str(event.get("event_type") or "").upper()
    source = str(event.get("source") or "").upper()
    if event_type in ("RISK_APPROVED", "RISK_REJECTED"):
        return "RISK"
    if event_type.startswith("ORDER_"):
        return "EXECUTOR"
    if event_type.startswith("POSITION_") or event_type in (
        "STOP_LOSS_UPDATED",
        "TAKE_PROFIT_UPDATED",
    ):
        return "EXECUTOR"
    if source in ("SCOUT", "ANALYST", "SKEPTIC"):
        return source
    if event_type in ("ANALYST_APPROVED", "SKEPTIC_VETOED", "SKEPTIC_APPROVED"):
        return "ANALYST" if event_type.startswith("ANALYST") else "SKEPTIC"
    return None


def _agent_activity(
    account_id: str, events: list[dict[str, Any]], session: Session
) -> dict[str, Any]:
    """The last structured output each component actually produced."""

    activity: dict[str, Any] = {
        role: {"role": role, "last_event": None, "recent": [], "status": "IDLE"}
        for role in _AGENT_ROLES
    }
    for event in events:
        role = _event_role(event)
        if role and role in activity and len(activity[role]["recent"]) < 6:
            activity[role]["recent"].append(event)
            if activity[role]["last_event"] is None:
                activity[role]["last_event"] = event
                activity[role]["status"] = _agent_status(event["event_type"])
                activity[role]["engine_id"] = event.get("engine_id")
                activity[role]["plan_id"] = event.get("plan_id")
                activity[role]["signal_id"] = event.get("signal_id")
    total = int(
        session.execute(
            select(func.count(LiveEventRecord.id)).where(
                LiveEventRecord.account_id == account_id
            )
        ).scalar_one()
    )
    activity["LOGGER"] = {
        "role": "LOGGER",
        "persisted_events": total,
        "last_event": events[0] if events else None,
        "last_event_at": events[0]["occurred_at"] if events else None,
        "status": "PERSISTING" if total else "IDLE",
        "note": (
            "Every row is written before it is sent. The id is the reconnect cursor, "
            "so refreshing or reconnecting does not erase history."
        ),
    }
    return activity


def _agent_status(event_type: str) -> str:
    if event_type.endswith("_VETOED"):
        return "VETOED"
    if event_type.endswith("_REJECTED"):
        return "REJECTED"
    if event_type.endswith("_APPROVED"):
        return "APPROVED"
    if event_type in ("ORDER_FILLED", "POSITION_OPENED"):
        return "FILLED"
    if event_type in ("ORDER_PREPARED", "ORDER_SUBMITTED", "ORDER_ACCEPTED"):
        return "SUBMITTED"
    if event_type == "MARKET_CONDITION_DETECTED":
        return "DISCOVERED"
    return "ACTIVE"



def _execution_readiness(account: Mapping[str, Any], config: Settings) -> dict[str, Any]:
    """The same per-account readiness the Accounts page uses, as a diagnosis."""

    from app.engines.wiring import normalise_mode

    mode = normalise_mode(account.get("execution_mode"))
    if mode == "paper":
        from app.paper.readiness import paper_readiness

        return paper_readiness(account)
    if mode not in ("demo", "live"):
        return {
            "ready": False,
            "note": f"execution_mode is {mode}",
            "gates": [],
        }
    try:
        from app.accounts import AccountService

        credentials: dict[str, str] = {}
        if (account.get("credentials") or {}).get("present"):
            credentials = AccountService(config=config).get_credentials(account["id"])
        if str(account.get("broker") or "").lower() == "mt5":
            from app.broker.mt5_account import mt5_execution_readiness

            return mt5_execution_readiness(account, credentials, config=config)
        if str(account.get("broker") or "").lower() == "ctrader":
            from app.broker.ctrader_account_execution import execution_readiness

            return execution_readiness(account, credentials, config=config)
    except Exception as exc:  # noqa: BLE001 - a diagnosis that fails is not ready
        return {"ready": False, "note": f"readiness unavailable: {exc}", "gates": []}
    return {"ready": False, "note": "no execution adapter exists", "gates": []}


def _execution_label(account: Mapping[str, Any]) -> dict[str, Any]:
    kind = _account_type(account)
    return {
        "label": "PAPER / SIMULATED" if kind == "PAPER" else kind,
        "simulated": kind == "PAPER",
        "broker": account.get("broker"),
        "mode": account.get("execution_mode"),
    }


def _execution_tape(
    account: Mapping[str, Any], events: list[dict[str, Any]], limit: int = 100
) -> list[dict[str, Any]]:
    """Orders as the platform recorded them, never as the browser hopes."""

    labels = _execution_label(account)
    by_order: dict[str, list[dict[str, Any]]] = {}
    by_signal: dict[str, list[dict[str, Any]]] = {}
    for event in sorted(events, key=lambda row: row.get("id") or 0):
        order_id = str(event.get("order_id") or "")
        signal_id = str(event.get("signal_id") or "")
        if order_id:
            by_order.setdefault(order_id, []).append(event)
        if signal_id:
            by_signal.setdefault(signal_id, []).append(event)
    tape: list[dict[str, Any]] = []
    for order in orders_for_account(account["id"], limit=limit):
        order_id = str(order.get("client_order_id") or "")
        related = list(by_order.get(order_id) or [])
        signal_id = next(
            (str(event.get("signal_id")) for event in related if event.get("signal_id")),
            "",
        )
        if signal_id:
            seen = {event["event_id"] for event in related}
            related.extend(
                event
                for event in by_signal.get(signal_id, [])
                if event["event_id"] not in seen
            )
        related.sort(key=lambda row: row.get("id") or 0)
        event = related[-1] if related else {}
        fill_event = next(
            (
                row
                for row in reversed(related)
                if row["event_type"]
                in (
                    "ORDER_FILLED",
                    "ORDER_ACCEPTED",
                    "ORDER_REJECTED",
                    "ORDER_SUBMITTED",
                    "ORDER_PREPARED",
                )
            ),
            event,
        )
        detail = fill_event.get("detail") or {}
        status = str(order.get("status") or "").lower()
        tape.append(
            {
                **order,
                "label": labels["label"],
                "simulated": labels["simulated"],
                "broker": order.get("broker") or labels["broker"],
                "requested_at": order.get("created_at"),
                "execution_time": order.get("updated_at")
                if status in ("filled", "closed", "partial")
                else None,
                "slippage": detail.get("slippage"),
                "spread": detail.get("spread"),
                "latency_ms": detail.get("latency_ms"),
                "confirmed_fill": status in ("filled", "closed"),
                "position_id": detail.get("position_id")
                or detail.get("broker_order_id"),
                "why": event.get("message") or order.get("message") or "",
                "signal_id": signal_id or None,
                "lifecycle": [
                    {
                        "event_type": row["event_type"],
                        "occurred_at": row["occurred_at"],
                        "message": row.get("message") or "",
                        "detail": row.get("detail") or {},
                    }
                    for row in related
                ],
            }
        )
    return tape


def _autonomous_state(
    engine: Mapping[str, Any], positions: int, events: list[dict[str, Any]]
) -> str:
    desired = str(engine.get("desired_state") or "STOPPED").upper()
    state = str(engine.get("state") or "STOPPED").upper()
    live = bool(engine.get("live"))
    if desired != "RUNNING":
        return "DISABLED"
    if state == "ERROR":
        return "ERROR"
    if state == "PAUSED":
        return "PAUSED"
    if not live:
        return "STARTING"
    recent_signal = any(
        event["event_type"] in ("SIGNAL_GENERATED", "ORDER_SUBMITTED")
        for event in events[:40]
    )
    if positions == 0 and not recent_signal:
        return "AUTONOMOUS — WAITING"
    return "AUTONOMOUS — ACTIVE"



def _broker_closed_trades(
    account_id: str, session: Session, limit: int = 50
) -> list[dict[str, Any]]:
    rows = list(
        session.execute(
            select(ExecutionRecord)
            .where(
                ExecutionRecord.account_id == account_id,
                ExecutionRecord.profit.is_not(None),
            )
            .order_by(ExecutionRecord.updated_at.desc())
            .limit(limit)
        ).scalars()
    )
    return [
        {
            "id": row.id,
            "client_order_id": row.client_order_id,
            "symbol": row.symbol,
            "side": str(row.side or "").upper(),
            "volume": _number(row.filled_volume or row.volume),
            "average_price": _number(row.average_price),
            "profit": _number(row.profit),
            "commission": _number(row.commission),
            "swap": _number(row.swap),
            "net": round(
                float(row.profit or 0.0)
                + float(row.commission or 0.0)
                + float(row.swap or 0.0),
                2,
            ),
            "closed_at": _iso(row.updated_at),
            "broker_order_id": row.broker_order_id,
            "label": "BROKER DEMO",
            "simulated": False,
        }
        for row in rows
    ]


def account_snapshot(
    account_id: str, *, config: Settings | None = None
) -> dict[str, Any]:
    """Everything the room renders for one account, at one instant."""

    cfg = config or settings
    account = _authorised_account(account_id, cfg)
    engine = _engine_view(account)
    if account.get("is_paper") or account.get("execution_mode") == "paper":
        book = _paper_book(account, cfg)
    else:
        book = _broker_book(account, cfg)

    with SessionLocal() as session:
        events = latest_events(account_ids=[account_id], limit=200, session=session)
        monitor, quotes = _market_monitor(account, engine, session, cfg, events)
        positions = _normalise_positions(
            account, book.get("positions") or [], quotes=quotes
        )
        if account.get("is_paper") or account.get("execution_mode") == "paper":
            performance = _paper_performance(book, book.get("summary") or {})
            closed = list(book.get("trades") or [])
            pending = len(
                [
                    order
                    for order in (book.get("orders") or [])
                    if str(order.get("status")).upper() == "PENDING"
                ]
            )
        else:
            performance = _broker_performance(
                account_id,
                session,
                book.get("deals")
                if "deals" not in (book.get("errors") or {})
                else None,
            )
            closed = _broker_closed_trades(account_id, session)
            pending = len(book.get("pending_orders") or [])
        agents = _agent_activity(account_id, events, session)
        tape = _execution_tape(account, events)

    summary = book.get("summary") or {}
    floating = summary.get("floating_pnl")
    if floating is None:
        floating = round(
            sum(float(item.get("unrealised_pnl") or 0.0) for item in positions), 2
        )
    realisation = performance.get("realised_pnl")
    daily = performance.get("daily_pnl")
    equity = summary.get("equity")
    free_margin = summary.get("free_margin")
    if free_margin is None:
        free_margin = summary.get("margin_free")
    used_margin = summary.get("used_margin")
    if used_margin is None:
        used_margin = summary.get("margin_used")
    gross = 0.0
    measured = False
    for position in positions:
        value = _notional(position, position.get("current_price"))
        if value is not None:
            gross += value
            measured = True
    if measured:
        performance["exposure"] = round(gross, 2)
    elif not (book.get("errors") or {}).get("positions") and not (
        book.get("errors") or {}
    ).get("snapshot"):
        #: The book was read and there are no open positions: exposure is zero,
        #: not "unknown". A failed broker read stays ``None``.
        performance["exposure"] = 0.0
    else:
        performance["exposure"] = None
    performance["balance"] = performance.get("balance") or summary.get("balance")
    performance["equity"] = performance.get("equity") or equity
    performance["floating_pnl"] = (
        performance.get("floating_pnl")
        if performance.get("floating_pnl") is not None
        else floating
    )
    performance["realised_pnl"] = (
        performance.get("realised_pnl")
        if performance.get("realised_pnl") is not None
        else realisation
    )
    performance["daily_pnl"] = (
        performance.get("daily_pnl")
        if performance.get("daily_pnl") is not None
        else daily
    )
    performance["metric_states"] = {
        "balance": "measured" if performance.get("balance") is not None else "unavailable",
        "equity": "measured" if performance.get("equity") is not None else "unavailable",
        "floating_pnl": "measured"
        if performance.get("floating_pnl") is not None
        else "not_calculated",
        "realised_pnl": "measured"
        if performance.get("realised_pnl") is not None
        else "not_calculated",
        "daily_pnl": "measured"
        if performance.get("daily_pnl") is not None
        else "not_calculated",
        "total_trades": "measured"
        if performance.get("total_trades") is not None
        else "not_calculated",
        "winning_trades": "measured"
        if performance.get("winning_trades") is not None
        else "not_calculated",
        "losing_trades": "measured"
        if performance.get("losing_trades") is not None
        else "not_calculated",
        "win_rate_pct": "measured"
        if performance.get("win_rate_pct") is not None
        else "not_calculated",
        "profit_factor": "measured"
        if performance.get("profit_factor") is not None
        else "not_calculated",
        "max_drawdown": "measured"
        if performance.get("max_drawdown") is not None
        else "not_calculated",
        "exposure": "measured"
        if performance.get("exposure") is not None
        else "not_calculated",
    }


    warnings: list[str] = []
    desired = str(engine.get("desired_state") or "STOPPED").upper()
    if desired == "RUNNING" and not engine.get("live"):
        warnings.append(
            "Autonomous trading is enabled but this worker is not live; the engine "
            "supervisor will start or recover it."
        )
    if engine.get("error_state"):
        warnings.append(f"Engine error: {engine['error_state']}")
    for scope, problem in (book.get("errors") or {}).items():
        if isinstance(problem, Mapping):
            text = problem.get("message") or problem.get("code")
        else:
            text = problem
        warnings.append(f"{scope}: {text}")
    if not events:
        warnings.append(
            "No lifecycle event has been recorded for this account yet. An idle engine "
            "is not an error; the feed will fill when it scans or trades."
        )
    if monitor and all(row.get("data_source") == "unavailable" for row in monitor):
        warnings.append(
            "No stored market data for the monitored symbols; prices are unavailable "
            "rather than invented."
        )
    if any(row.get("is_stale") for row in monitor):
        warnings.append(
            "At least one monitored instrument has stale data; the engine's data guard "
            "will refuse a setup until it is fresh."
        )

    from app.market_data.quotes import quotes as quote_feed

    feed = quote_feed.snapshot()
    stale_symbols = [row["symbol"] for row in monitor if row.get("is_stale")]
    fresh_symbols = [row["symbol"] for row in monitor if row.get("is_stale") is False]
    if feed.get("running") and feed.get("connected"):
        market_connectivity = "quote_feed"
    elif monitor and any(row.get("price") is not None for row in monitor):
        market_connectivity = "stored_historical"
    else:
        market_connectivity = "unavailable"
    execution_mode = str(account.get("execution_mode") or "disabled").lower()
    readiness = _execution_readiness(account, cfg)
    execution_available = bool(readiness.get("ready"))
    failed_gates = [
        str(gate.get("detail") or gate.get("gate"))
        for gate in readiness.get("gates") or []
        if not gate.get("ok")
    ]
    execution_reason = "; ".join(failed_gates) or str(readiness.get("note") or "")
    if not account.get("is_enabled", True):
        execution_available = False
        execution_reason = execution_reason or "account is disabled"
    account_errors = book.get("errors") or {}
    account_connected = not bool(account_errors.get("snapshot"))
    labels = _execution_label(account)
    status = {
        "event_stream": {
            "storage": "available",
            "last_event_at": events[0]["occurred_at"] if events else None,
            "note": "The socket status is client-side; this is the durable stream.",
        },
        "account_connection": {
            "state": "internal_ledger"
            if account.get("is_paper")
            else ("connected" if account_connected else "unavailable"),
            "label": labels["label"],
            "detail": ""
            if account_connected
            else str((account_errors.get("snapshot") or {}).get("message", "")),
        },
        "engine": {
            "desired_state": engine.get("desired_state") or "NOT_SET",
            "actual_state": engine.get("state") or "UNKNOWN",
            "live": bool(engine.get("live")),
            "heartbeat_at": engine.get("heartbeat_at"),
        },
        "execution": {
            "mode": execution_mode,
            "available": execution_available,
            "reason": execution_reason,
            "label": labels["label"],
            "readiness": {
                "ready": execution_available,
                "gates": readiness.get("gates") or [],
                "simulated": bool(readiness.get("simulated")),
            },
        },
        "market_data": {
            "provider": cfg.market_data_provider,
            "connectivity": market_connectivity,
            "quote_feed": {
                "running": bool(feed.get("running")),
                "connected": bool(feed.get("connected")),
                "stale_quotes": feed.get("stale", 0),
                "error": feed.get("error"),
            },
            "monitored": len(monitor),
            "fresh": len(fresh_symbols),
            "stale": len(stale_symbols),
            "stale_symbols": stale_symbols,
            "threshold_minutes": {
                row["symbol"]: row.get("freshness_threshold_minutes")
                for row in monitor
            },
        },
    }

    connection = {
        "broker": account.get("broker"),
        "environment": account.get("environment"),
        "execution_mode": account.get("execution_mode"),
        "label": labels["label"],
        "simulated": labels["simulated"],
    }
    return {
        "schema": 1,
        "generated_at": _iso(datetime.now(UTC)),
        "account": {
            "id": account["id"],
            "name": account["name"],
            "account_type": _account_type(account),
            "broker": account.get("broker"),
            "environment": account.get("environment"),
            "execution_mode": account.get("execution_mode"),
            "currency": account.get("currency"),
            "leverage": account.get("leverage"),
            "owner_scope": account.get("owner_scope"),
            "status": account.get("status"),
            "is_enabled": account.get("is_enabled"),
            "strategy_key": account.get("strategy_key"),
            "symbols": list(account.get("symbols") or []),
            "timeframes": list(account.get("timeframes") or []),
        },
        "connection": connection,
        "status": status,
        "engine": engine,
        "autonomous_state": _autonomous_state(engine, len(positions), events),
        "money": {
            "balance": summary.get("balance"),
            "equity": equity,
            "free_margin": free_margin,
            "used_margin": used_margin,
            "floating_pnl": floating,
            "realised_pnl": realisation,
            "daily_pnl": daily,
            "withdrawable": summary.get("withdrawable"),
            "margin_level": summary.get("margin_level"),
            "currency": account.get("currency"),
            "metric_states": {
                "balance": "measured" if summary.get("balance") is not None else "unavailable",
                "equity": "measured" if equity is not None else "unavailable",
                "free_margin": "measured" if free_margin is not None else "not_reported",
                "used_margin": "measured" if used_margin is not None else "not_reported",
                "floating_pnl": "measured" if floating is not None else "not_calculated",
                "realised_pnl": "measured" if realisation is not None else "not_calculated",
                "daily_pnl": "measured" if daily is not None else "not_calculated",
                "withdrawable": "measured"
                if summary.get("withdrawable") is not None
                else "not_applicable",
                "margin_level": "measured"
                if summary.get("margin_level") is not None
                else "not_applicable",
            },
        },
        "counts": {
            "open_positions": len(positions),
            "pending_orders": pending,
            "monitored_instruments": len(monitor),
            "execution_records": len(tape),
            "closed_trades": len(closed),
        },
        "last_heartbeat": engine.get("heartbeat_at")
        or account.get("last_snapshot_at"),
        "last_event_at": events[0]["occurred_at"] if events else None,
        "positions": positions,
        "closed_trades": closed,
        "execution_tape": tape,
        "market_monitor": monitor,
        "agents": agents,
        "performance": performance,
        "events": events[:100],
        "cursor": int(events[0]["id"]) if events else 0,
        "warnings": warnings,
        "errors": book.get("errors") or {},
    }

