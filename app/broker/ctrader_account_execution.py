"""Per-account cTrader execution, inside the existing safety envelope.

A registered account owns its credentials, so an execution adapter can be built
for *that* account instead of for whatever the deployment environment happens to
hold.  Everything else is unchanged on purpose:

* ``CTRADER_EXECUTION_ENABLED`` and ``CTRADER_API_APPROVED`` are still required
  (the adapter constructor refuses without them);
* a live account is refused unless the deployment permits live trading *and*
  that account carries a recorded live authorisation (AM-1); a demo account is
  never given the live host;
* the routing host is derived from the environment, never from a form field;
* the simulated backend remains the default, so a test can exercise the path
  without a network or a terminal;
* risk, idempotency and the kill switch live above this adapter and are not
  re-implemented here.

M4 wires one adapter per engine.  Until then this factory is the seam: the
payload of an order still comes from the strategy and the risk gate, never from
the account registry.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from pydantic import SecretStr

from app.broker.ctrader_execution import CTraderExecutionAdapter
from app.broker.ctrader_oauth import DEMO_HOST, LIVE_HOST
from app.broker.errors import BrokerNotConfigured, LiveTradingRefused
from app.config import Settings, settings
from app.engines.wiring import engine_wiring

__all__ = [
    "AccountExecutionRefused",
    "build_account_execution_adapter",
    "execution_readiness",
    "overlay_for_account",
]

logger = logging.getLogger(__name__)


class AccountExecutionRefused(LiveTradingRefused):
    """A per-account execution adapter was requested for an unsupported case."""


def overlay_for_account(
    account: Mapping[str, Any],
    credentials: Mapping[str, str],
    *,
    config: Settings | None = None,
    symbols: Mapping[str, int] | None = None,
) -> Settings:
    """A Settings copy that carries *this account's* identity.

    A copy is used rather than mutating the process settings: one account's
    credentials must never become another account's session.
    """

    cfg = config or settings
    environment = str(account.get("environment") or "").lower()
    if environment not in ("demo", "live"):
        raise AccountExecutionRefused(
            f"unknown environment {environment!r}", code="ENVIRONMENT_INVALID"
        )
    if environment == "live":
        if not cfg.live_trading_permitted:
            raise AccountExecutionRefused(
                "Live cTrader execution needs the full live conjunction: "
                + "; ".join(cfg.live_blocking_reasons),
                code="LIVE_ACCOUNT_LOCKED",
            )
        if not account.get("live_trading_authorised"):
            raise AccountExecutionRefused(
                "this account has no recorded live authorisation; request it and "
                "have it activated before an order can be placed",
                code="LIVE_ACCOUNT_NOT_AUTHORISED",
            )
    account_id = str(credentials.get("account_id") or "").strip()
    if not account_id.isdigit():
        raise BrokerNotConfigured(
            "the stored credentials have no numeric cTrader account id"
        )
    access_token = str(credentials.get("access_token") or "").strip()
    if not access_token:
        raise BrokerNotConfigured(
            "the stored credentials have no access token; complete the OAuth flow"
        )

    overlay = cfg.model_copy(deep=True)
    overlay.ctrader_is_demo = environment == "demo"
    overlay.ctrader_host = DEMO_HOST if environment == "demo" else LIVE_HOST
    overlay.ctrader_account_id = account_id
    client_id = str(credentials.get("client_id") or "").strip()
    if client_id:
        overlay.ctrader_client_id = client_id
    client_secret = str(credentials.get("client_secret") or "").strip()
    if client_secret:
        overlay.ctrader_client_secret = SecretStr(client_secret)
    overlay.ctrader_access_token = SecretStr(access_token)
    refresh_token = str(credentials.get("refresh_token") or "").strip()
    if refresh_token:
        overlay.ctrader_refresh_token = SecretStr(refresh_token)
    if symbols:
        overlay.ctrader_symbol_ids = ",".join(
            f"{symbol.upper()}={int(symbol_id)}"
            for symbol, symbol_id in sorted(symbols.items())
        )
    return overlay


def execution_readiness(
    account: Mapping[str, Any],
    credentials: Mapping[str, str] | None,
    *,
    config: Settings | None = None,
    symbols: Mapping[str, int] | None = None,
) -> dict:
    """Report whether an order *could* be placed for this account.

    This is a diagnosis, not an authorisation: it sends nothing, and the risk
    gate, the kill switch and the idempotency ledger still decide at submission
    time.  Every gate is named so an operator can see which one is missing.
    """

    cfg = config or settings
    creds = dict(credentials or {})
    gates: list[dict[str, Any]] = []

    def gate(name: str, ok: bool, detail: str) -> None:
        gates.append({"gate": name, "ok": bool(ok), "detail": detail})

    environment = str(account.get("environment") or "").lower()
    if environment == "demo":
        environment_ok, environment_detail = True, "demo account"
    elif environment == "live":
        gaps = cfg.live_blocking_reasons
        authorised = bool(account.get("live_trading_authorised"))
        environment_ok = bool(not gaps and authorised)
        if gaps:
            environment_detail = "live account refused: " + "; ".join(gaps)
        elif not authorised:
            environment_detail = (
                "live account has no recorded authorisation; request it and have "
                "it activated"
            )
        else:
            environment_detail = (
                "live account; the deployment permits live trading and this "
                "account is authorised"
            )
    else:
        environment_ok, environment_detail = False, f"unknown environment {environment!r}"
    gate("environment", environment_ok, environment_detail)
    wiring = engine_wiring(account)
    #: A broker readiness report asks whether an engine would reach a *broker*:
    #: a paper account is wired (to its ledger) and must still read not-ready here.
    gate("engine_wiring", wiring["reaches_broker"], wiring["detail"])
    gate(
        "credentials",
        bool(creds.get("access_token"))
        and str(creds.get("account_id") or "").isdigit(),
        "access token and numeric account id present"
        if bool(creds.get("access_token")) and str(creds.get("account_id") or "").isdigit()
        else "store an access token and the numeric account id",
    )
    gate(
        "execution_layer",
        bool(cfg.execution_layer_enabled),
        "EXECUTION_LAYER_ENABLED is on"
        if cfg.execution_layer_enabled
        else "EXECUTION_LAYER_ENABLED is off (deployment decision)",
    )
    gate(
        "ctrader_execution",
        bool(cfg.ctrader_execution_enabled),
        "CTRADER_EXECUTION_ENABLED is on"
        if cfg.ctrader_execution_enabled
        else "CTRADER_EXECUTION_ENABLED is off (separate orders-scope approval)",
    )
    gate(
        "api_approval",
        bool(cfg.ctrader_api_approved),
        "CTRADER_API_APPROVED is on"
        if cfg.ctrader_api_approved
        else "CTRADER_API_APPROVED is off",
    )
    symbol_map = symbols or {}
    gate(
        "symbol_map",
        bool(symbol_map),
        f"{len(symbol_map)} symbol id(s) known"
        if symbol_map
        else "run symbol discovery so the session knows broker symbol ids",
    )

    return {
        "broker": "ctrader",
        "account": account.get("id"),
        "environment": environment,
        "ready": all(item["ok"] for item in gates),
        "gates": gates,
        "simulated": bool(cfg.ctrader_execution_simulated),
        "note": (
            "Readiness is not an order. The engine factory builds this account an "
            "adapter for demo and live only, and a live order additionally needs "
            "the deployment conjunction, this account's recorded authorisation, "
            "execution_mode=live, a released kill switch and intact daily "
            "counters; the risk gate and the ledger still decide at submission "
            "time."
        ),
    }


def build_account_execution_adapter(
    account: Mapping[str, Any],
    credentials: Mapping[str, str],
    *,
    config: Settings | None = None,
    symbols: Mapping[str, int] | None = None,
    backend=None,
) -> CTraderExecutionAdapter:
    """Build the adapter for one demo account, keeping every existing gate."""

    overlay = overlay_for_account(
        account, credentials, config=config, symbols=symbols
    )
    logger.info(
        "Building a per-account cTrader execution adapter",
        extra={
            "event": "ctrader_account_adapter",
            "account": account.get("id"),
            "environment": account.get("environment"),
            "simulated": bool(overlay.ctrader_execution_simulated),
        },
    )
    return CTraderExecutionAdapter(overlay, backend=backend)
