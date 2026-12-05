"""Live quotes: read-only, explicit start, no order path.

Three routes and no more:

* ``GET /api/quotes`` — the current feed state and whatever bid/ask the broker has sent;
* ``POST /api/quotes/start`` — open the read-only session (an action, so it is a POST);
* ``POST /api/quotes/stop`` — close it.

There is deliberately no way to place anything here. The session behind it is created with
``read_only=True``, so even a future caller cannot trade through it.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.market_data.quotes import QuoteService, quotes

router = APIRouter(prefix="/api", tags=["quotes"])


class QuoteStartRequest(BaseModel):
    symbols: list[str] | None = Field(
        default=None,
        description="Symbols to subscribe. Omitted means the deployment watchlist.",
    )


@router.get("/quotes")
def read_quotes() -> dict:
    """What the feed knows right now — including why it knows nothing."""

    return quotes.snapshot()


@router.post("/quotes/start")
def start_quotes(payload: QuoteStartRequest | None = None) -> dict:
    symbols = (payload.symbols if payload else None) or None
    if symbols:
        cleaned = [symbol.strip().upper() for symbol in symbols if symbol and symbol.strip()]
        if not cleaned:
            raise HTTPException(status_code=422, detail="no usable symbols supplied")
        symbols = cleaned
    try:
        return quotes.start(symbols)
    except Exception as exc:  # noqa: BLE001 - a refusal is the answer
        code = str(getattr(exc, "code", "QUOTE_START_REFUSED"))
        raise HTTPException(
            status_code=400, detail={"code": code, "message": str(exc)}
        ) from exc


@router.post("/quotes/stop")
def stop_quotes() -> dict:
    return quotes.stop()
