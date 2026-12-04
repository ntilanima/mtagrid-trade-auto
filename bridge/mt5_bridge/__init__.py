"""The Windows MetaTrader 5 bridge.

Ubuntu cannot run the official ``MetaTrader5`` package (it is Windows-only), so
the trading application talks to this service instead:

    Ubuntu Forex AutoBot  --HTTPS + bearer token-->  MT5 bridge (Windows)
                                                        |
                                                  MetaTrader 5 terminal
                                                        |
                                                EGM Securities DEMO account

The bridge is deliberately small and single-purpose: it exposes the terminal
operations the Ubuntu ``MT5BridgeBackend`` already calls, authenticates every
request, refuses a live account for anything that could place or change an
order, and never logs a credential.
"""

__all__ = ["__version__"]

__version__ = "1.0.0"
