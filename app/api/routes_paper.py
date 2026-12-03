"""Paper-trading endpoints. Every response is explicitly PAPER."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.schemas import PaperTickRequest
from app.api.serializers import resolve_instrument
from app.config import settings
from app.db.database import get_db
from app.market_data.service import MarketDataError
from app.paper.service import PAPER, PaperTradingService

router = APIRouter(prefix="/api/paper", tags=["paper-trading"])


@router.get("/account")
def account(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    return service.account_summary()


@router.get("/positions")
def positions(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    return {
        "open_positions": service.positions(),
        "label": PAPER,
        "note": "Simulated positions. No broker order exists for any of them.",
    }


@router.get("/trades")
def trades(
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> dict:
    service = PaperTradingService(db, settings)
    return {
        "trades": service.trades(limit=limit),
        "label": PAPER,
        "note": "Simulated fills. No real money moved.",
    }


@router.get("/performance")
def performance(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    return service.performance()


@router.post("/tick")
def tick(payload: PaperTickRequest, db: Session = Depends(get_db)) -> dict:
    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    service = PaperTradingService(db, settings)
    try:
        return service.tick(symbol, timeframe, limit=payload.limit)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/reset")
def reset(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    summary = service.reset()
    return {"reset": True, "account": summary, "label": PAPER}
