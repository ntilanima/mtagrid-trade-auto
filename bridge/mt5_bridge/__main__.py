"""``python -m bridge.mt5_bridge`` runs the bridge."""

from __future__ import annotations

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
