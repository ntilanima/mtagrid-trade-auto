"""Advisory explanation endpoints.

The assistant explains; it never decides.  No route here can change state.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.ai.explainer import MarketExplainer
from app.api.schemas import ExplainRequest
from app.api.serializers import resolve_instrument
from app.config import settings
from app.db.database import get_db
from app.market_data.service import MarketDataError

router = APIRouter(prefix="/api/ai", tags=["ai-advisory"])


@router.post("/explain")
def explain(payload: ExplainRequest, db: Session = Depends(get_db)) -> dict:
    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    explainer = MarketExplainer(db, settings)
    try:
        return explainer.explain(symbol, timeframe, limit=payload.limit)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
