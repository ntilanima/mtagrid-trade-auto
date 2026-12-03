"""Backwards-compatible wrapper around the trend strategy.

The original starter exposed ``evaluate_ema_rsi``.  It now delegates to the
registered deterministic strategy so existing scripts keep working.
"""

from __future__ import annotations

import pandas as pd

from app.strategies.ema_trend import EmaTrendStrategy


def evaluate_ema_rsi(frame: pd.DataFrame) -> dict:
    """Return a simple ``direction``/``reason`` dict for the latest bar."""

    signal = EmaTrendStrategy().latest_signal(frame)
    if signal is None:
        return {"direction": "NONE", "reason": "No qualifying setup"}
    return {"direction": signal.direction, "reason": "; ".join(signal.reasons)}
