"""riskdesk: read-only risk checks for lending markets.

Layout (hexagonal):
- ``domain``: pure standard library. Models, calculations and the ports the domain needs.
- ``adapters``: implementations of those ports (chain RPC, SQLite store, notifiers).
- ``app``: wiring and the command line.
"""

__version__ = "0.1.0"
