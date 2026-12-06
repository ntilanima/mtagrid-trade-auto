"""The provider-facing MT5 bridge: the same HTTP contract, a managed backend.

Deployable on its own: ``python -m mt5_provider`` (or ``bridge.mt5_provider`` with
the repository root on the path). It implements the surface the application
already speaks, so switching transport means changing ``MT5_BRIDGE_URL`` and
nothing else.
"""

from __future__ import annotations

from .app import VERSION, create_app
from .provider import (
    OrderOutcomeUnknown,
    ProviderClient,
    ProviderError,
    SimulatedProvider,
)
from .service import ProviderGateway
from .settings import ProviderSettings

__all__ = [
    "OrderOutcomeUnknown",
    "ProviderClient",
    "ProviderError",
    "ProviderGateway",
    "ProviderSettings",
    "SimulatedProvider",
    "VERSION",
    "create_app",
]
