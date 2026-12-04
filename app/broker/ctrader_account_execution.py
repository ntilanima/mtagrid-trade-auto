"""Per-account cTrader execution, inside the existing safety envelope.

A registered account owns its credentials, so an execution adapter can be built
for *that* account instead of for whatever the deployment environment happens to
hold.  Everything else is unchanged on purpose:

* ``CTRADER_EXECUTION_ENABLED`` and ``CTRADER_API_APPROVED`` are still required
  (the adapter constructor refuses without them);
* the account must be *demo*; a live account is refused here, before any host or
  credential is touched;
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
from app.broker.ctrader_oauth import DEMO_HOST
from app.broker.errors import BrokerNotConfigured, LiveTradingRefused
from app.config import Settings, settings

__all__ = ["build_account_execution_adapter", "overlay_for_account"]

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
    if environment == "live":
        raise AccountExecutionRefused(
            "Live cTrader execution is locked in this build; only a demo account "
            "may be given an execution adapter.",
            code="LIVE_ACCOUNT_LOCKED",
        )
    if environment != "demo":
        raise AccountExecutionRefused(
            f"unknown environment {environment!r}", code="ENVIRONMENT_INVALID"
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
    overlay.ctrader_is_demo = True
    overlay.ctrader_host = DEMO_HOST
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
