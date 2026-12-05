"""Read one account's own broker feed, in the shape the analysis pipeline expects.

There are two kinds of market data in this platform and they are not interchangeable:

* the **shared stored series** — one row per symbol and timeframe, written by the
  deployment's market-data provider, which is what ``/api/analysis`` has always
  analysed and what every account scope reads;
* **an account's own feed** — bars read through that account's broker session
  (``/api/accounts/{id}/candles``). The whitepaper has each engine owning its own
  subscription, so an account can legitimately see different prices from the shared
  series, and a five-account console should be able to show whose bars it is reading.

This module turns the second into the same :class:`MarketDataBundle`, so indicators,
quality and freshness are computed by the *same* code either way — a per-account read
must not grow a second implementation of the maths.

The read opens the account's session. It places nothing, and the bundle says so by
carrying ``account_id`` and ``synced=False``: these bars were fetched just now, not
stored.
"""

from __future__ import annotations

import pandas as pd
from sqlalchemy.orm import Session

from app.accounts.session_service import AccountSessionService, SessionUnavailable
from app.config import Settings
from app.market_data.quality import normalise_candles, quality_report
from app.market_data.service import MarketDataBundle, MarketDataError


def account_bundle(
    session: Session,
    config: Settings,
    account_id: str,
    symbol: str,
    timeframe: str,
    limit: int = 400,
) -> MarketDataBundle:
    """Bars read through ``account_id``'s session, validated like any other frame."""

    try:
        #: The session service owns its own database session: it is not handed one.
        payload = AccountSessionService().candles(
            account_id, symbol, timeframe, count=max(60, int(limit))
        )
    except SessionUnavailable as exc:
        #: A closed session is not a data problem: it is the honest reason this
        #: account has no bars to show, so it is reported as such.
        raise MarketDataError(f"{account_id} has no open session: {exc}") from exc
    except ValueError as exc:
        raise MarketDataError(f"{account_id}: {exc}") from exc

    rows = payload.get("candles") or []
    if not rows:
        raise MarketDataError(f"{account_id} returned no candles for {symbol} {timeframe}")

    provider = str(payload.get("source") or "account")
    frame = pd.DataFrame(rows)
    try:
        frame = normalise_candles(frame, symbol, timeframe, source=provider)
    except Exception as exc:  # noqa: BLE001 - translated into a market-data error
        raise MarketDataError(f"{account_id} returned unusable candles: {exc}") from exc

    return MarketDataBundle(
        frame=frame,
        source=provider,
        is_synthetic=bool(payload.get("is_synthetic")),
        quality=quality_report(frame, timeframe),
        #: Fetched now, not served from storage: "synced" would understate it.
        synced=False,
        provider=provider,
        warnings=[],
        #: This account's session answered, which is not the same claim as the
        #: deployment provider being verified — so it is left unasserted.
        provider_verified=None,
        max_age_minutes=config.max_bar_age_minutes(timeframe),
        account_id=account_id,
    )


def bundle_for(
    session: Session,
    config: Settings,
    symbol: str,
    timeframe: str,
    limit: int,
    account_id: str | None = None,
) -> MarketDataBundle:
    """The bundle an analysis call should use: shared series, or one account's feed."""

    if account_id:
        return account_bundle(session, config, account_id, symbol, timeframe, limit)

    from app.market_data.service import MarketDataService

    return MarketDataService(session, config).get_candles(symbol, timeframe, limit=limit)
