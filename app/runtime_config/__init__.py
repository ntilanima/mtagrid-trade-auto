"""Runtime configuration: typed, persisted, validated and audited.

Import :data:`runtime` for the process-wide document. Deployment safety controls
are deliberately not part of it.
"""

from app.runtime_config.schema import (
    SECTION_LABELS,
    SECTION_MODELS,
    RuntimeSettings,
)
from app.runtime_config.service import (
    RuntimeConfig,
    SettingsValidationError,
    runtime,
    session_allows,
)

__all__ = [
    "RuntimeConfig",
    "RuntimeSettings",
    "SECTION_LABELS",
    "SECTION_MODELS",
    "SettingsValidationError",
    "runtime",
    "session_allows",
]
