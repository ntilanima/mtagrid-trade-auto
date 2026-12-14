"""Which execution modes an engine is wired to an adapter for.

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

Two tuples now, because two different questions are asked of the same word:

* :data:`BROKER_MODES` — the modes whose adapter **reaches a broker**. This is
  what authorisation, the live conjunction and the readiness wording ask about;
* :data:`LEDGER_MODES` — the modes whose adapter is the internal paper ledger.
  An engine trades it exactly like a demo engine trades an account (fills,
  stops, equity), with a simulated fill instead of a broker call.

:data:`EXECUTION_MODES` is what the factory and the worker use: every mode in it
must have an adapter and an execution engine, or the mode is not executable.
``disabled`` is in neither, which is the point.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "BLOCKED_START_PREFIX",
    "BROKER_MODES",
    "EXECUTION_MODES",
    "LEDGER_MODES",
    "engine_wiring",
    "is_blocked_start",
    "is_configuration_refusal",
    "normalise_mode",
]

#: The ``pause_reason`` prefix that records a start refused by *configuration*.
#: The supervisor and the process runner write it; the autonomous service reads
#: it so a missing approval, bridge or credential does not spend the crash
#: recovery budget on a refusal no retry can fix.
BLOCKED_START_PREFIX = "blocked: "

#: The execution modes whose engines are wired to a per-account broker adapter.
BROKER_MODES: tuple[str, ...] = ("demo", "live")

#: The execution modes whose engines are wired to this account's paper ledger.
LEDGER_MODES: tuple[str, ...] = ("paper",)

#: Every mode an engine can be given an adapter *and* an execution engine for.
EXECUTION_MODES: tuple[str, ...] = BROKER_MODES + LEDGER_MODES


def normalise_mode(value: Any) -> str:
    """The stored mode, lower-cased, with the absent case made explicit.

    ``None``/``""`` read as ``disabled`` because that is what the database column
    means; it is never treated as "some mode that might trade".
    """

    text = str(value or "").strip().lower()
    return text or "disabled"


def engine_wiring(account: Mapping[str, Any]) -> dict[str, Any]:
    """Whether an engine for this account would be wired to an adapter.

    A diagnosis, not permission. The deployment conjunction, the account's own
    recorded authorisation, the risk gate, the kill switch and the ledger are
    still evaluated exactly where they were; this only answers the question the
    readiness report could not answer before: *would an engine even be given an
    adapter?* — and, separately, whether that adapter is a broker or the ledger.
    """

    mode = normalise_mode(account.get("execution_mode"))
    wires = mode in EXECUTION_MODES
    reaches_broker = mode in BROKER_MODES
    if reaches_broker:
        detail = (
            f"execution_mode is {mode}: the engine is wired to a per-account "
            "broker adapter"
        )
    elif mode in LEDGER_MODES:
        detail = (
            "execution_mode is paper: the engine trades this account's own paper "
            "ledger — it fills, manages stops and reports equity like a demo "
            "account, and no broker is contacted"
        )
    elif mode == "disabled":
        detail = (
            "execution_mode is disabled: this account's engine cannot place an order"
        )
    else:
        detail = f"execution_mode {mode!r} is not an execution mode"
    return {
        "execution_mode": mode,
        "wires_adapter": bool(wires),
        "reaches_broker": bool(reaches_broker),
        "detail": detail,
    }


def is_blocked_start(pause_reason: str | None) -> bool:
    """Whether a recorded ``pause_reason`` is a start blocked by configuration."""

    return str(pause_reason or "").startswith(BLOCKED_START_PREFIX)


def is_configuration_refusal(exc: BaseException) -> bool:
    """Whether a worker-start failure is a configuration refusal, not a crash.

    ``BrokerNotConfigured`` (an approval, bridge, credential or registry gap),
    ``BrokerUnavailable`` (this host cannot offer the integration) and
    ``LiveTradingRefused`` (an authorisation gate) all say the same thing:
    nothing is broken that a retry could repair.  An ``AccountError`` is the
    registry's half of the same answer — no stored credential, no account.

    A ``BrokerConnectionError`` is deliberately **not** here.  An unreachable
    broker can come back, so it remains a failed start worth retrying.
    """

    from app.accounts import AccountError
    from app.broker.errors import (
        BrokerNotConfigured,
        BrokerUnavailable,
        LiveTradingRefused,
    )

    return isinstance(
        exc, (AccountError, BrokerNotConfigured, BrokerUnavailable, LiveTradingRefused)
    )
