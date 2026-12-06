"""Which execution modes an engine is wired to a broker adapter for.

There is exactly **one** list, and three callers read it:

* :func:`app.engines.factory.build_worker` builds a per-account adapter for these
  modes and nothing else;
* :attr:`app.engines.worker.EngineWorker.submits_to_broker` trusts the same list;
* the per-account readiness reports (`/api/accounts/{id}/readiness`, surfaced in
  the console) ask :func:`engine_wiring` before they can say ``ready``.

**Why a module instead of a literal.** The factory used to carry
``if mode == "demo"`` while the worker and the readiness reports both assumed
``demo`` *and* ``live``. A ``live`` account could therefore satisfy every
Article 1 condition, report ``ready: true``, start an engine — and record its
signals, because no adapter had been built for it. The three places must agree,
so they agree here.

Adding a mode to :data:`BROKER_MODES` is the only way to make an engine trade.
It is deliberately two entries: ``paper`` is the ledger, ``disabled`` is a
stopped account, and neither may ever submit.
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = ["BROKER_MODES", "engine_wiring", "normalise_mode"]

#: The execution modes whose engines are wired to a per-account broker adapter.
BROKER_MODES: tuple[str, ...] = ("demo", "live")


def normalise_mode(value: Any) -> str:
    """The stored mode, lower-cased, with the absent case made explicit.

    ``None``/``""`` read as ``disabled`` because that is what the database column
    means; it is never treated as "some mode that might trade".
    """

    text = str(value or "").strip().lower()
    return text or "disabled"


def engine_wiring(account: Mapping[str, Any]) -> dict[str, Any]:
    """Whether an engine for this account would be wired to the broker.

    A diagnosis, not permission. The deployment conjunction, the account's own
    recorded authorisation, the risk gate, the kill switch and the ledger are
    still evaluated exactly where they were; this only answers the question the
    readiness report could not answer before: *would an engine even be given an
    adapter?*
    """

    mode = normalise_mode(account.get("execution_mode"))
    wires = mode in BROKER_MODES
    if wires:
        detail = (
            f"execution_mode is {mode}: the engine is wired to a per-account "
            "broker adapter"
        )
    elif mode == "paper":
        detail = (
            "execution_mode is paper: signals are recorded in the ledger and no "
            "broker order is created (set demo or live to trade)"
        )
    elif mode == "disabled":
        detail = (
            "execution_mode is disabled: this account's engine cannot place an order"
        )
    else:
        detail = f"execution_mode {mode!r} is not a broker mode"
    return {"execution_mode": mode, "wires_adapter": bool(wires), "detail": detail}
