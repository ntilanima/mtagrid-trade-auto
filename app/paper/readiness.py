"""Whether a paper account could trade its ledger, gate by gate.

The broker readiness reports answer *"would an order reach a broker?"*. For a
paper account the answer is deliberately no — and that is not a fault, because
the engine trades this account's own ledger. Reporting it through the broker gate
list made a healthy paper account look broken ("engine_wiring: false"), which is
the same class of confusion as showing a deployment transport as a registered
account.

So the paper report keeps the shape (``ready``, ``gates``, ``simulated``) and
answers the paper question instead. Nothing here opens a connection or places
anything: it is a diagnosis of configuration.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.engines.wiring import engine_wiring

__all__ = ["paper_readiness"]


def paper_readiness(account: Mapping[str, Any]) -> dict[str, Any]:
    """The gates a paper account must pass to fill its own ledger."""

    gates: list[dict[str, Any]] = []

    def gate(name: str, ok: bool, detail: str) -> None:
        gates.append({"gate": name, "ok": bool(ok), "detail": detail})

    wiring = engine_wiring(account)
    gate("engine_wiring", wiring["wires_adapter"], wiring["detail"])

    account_id = str(account.get("id") or "")
    gate(
        "ledger",
        bool(account_id),
        "this account's own ledger row (created on first use)"
        if account_id
        else "no account id: a per-account ledger cannot be addressed",
    )

    symbols = [str(item).strip() for item in account.get("symbols") or [] if str(item).strip()]
    gate(
        "symbols",
        bool(symbols),
        f"{len(symbols)} symbol(s) configured"
        if symbols
        else "the account has no allowed symbols",
    )
    timeframes = [
        str(item).strip() for item in account.get("timeframes") or [] if str(item).strip()
    ]
    gate(
        "timeframes",
        bool(timeframes),
        f"{len(timeframes)} timeframe(s) configured"
        if timeframes
        else "the account has no timeframes to evaluate",
    )

    #: Not a missing requirement — a different one. A paper fill needs no broker
    #: session, credential or gateway, and saying "ok" with the reason is more
    #: honest than an empty green tick.
    gate(
        "broker",
        True,
        "not required: this account fills its own paper ledger and contacts no broker",
    )

    return {
        "broker": "paper",
        "account": account_id or None,
        "environment": str(account.get("environment") or "").lower() or None,
        "ready": all(item["ok"] for item in gates),
        "gates": gates,
        "simulated": True,
        "reaches_broker": False,
        "note": (
            "Ready here means this account's engine can fill its own ledger: "
            "simulated prices from stored candles, the same risk gate and exposure "
            "cap as a demo account, and no broker order. A broker readiness report "
            "for the same account is correctly not ready — it answers a different "
            "question."
        ),
    }
