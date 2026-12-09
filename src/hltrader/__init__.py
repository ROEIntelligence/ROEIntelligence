"""HL-trader: paper-only trading harness for Hyperliquid HIP-3 stock and index perpetuals.

The import name is hltrader. The terminal command is hl-trader.

HARD RULES (enforced in code and tests):
  * No real trading. No private keys. No wallet signing. Only the public /info endpoint is ever called.
  * Every order passes the deterministic RiskManager. The RiskManager is plain code, never an LLM.
  * Any future live order must sit in the approval queue in state PENDING_APPROVAL.
"""
__version__ = "0.1.0"

# Single source of truth for the live-trading kill: nothing in this package flips it.
LIVE_TRADING_ENABLED = False
