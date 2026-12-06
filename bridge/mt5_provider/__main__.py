"""``python -m mt5_provider`` runs the provider bridge."""

from __future__ import annotations

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
