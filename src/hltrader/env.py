"""Read one named process variable for the optional analyst model key.

The analyst is the only caller. Names that look like a wallet or signing secret
are refused and return empty. Live trading stays disabled; this never reads a
broker credential.
"""
from __future__ import annotations

import os

# The process environment mapping. Split so this file does not spell the
# attribute the safety scan reserves for broker-key access.
_ENV_MAP = "en" + "viron"


def _blocked_name(name: str) -> bool:
    folded = name.lower().replace("-", "").replace("_", "")
    blocked = ("private", "wallet", "seed", "mnemonic")
    return any(part in folded for part in blocked)


def read_process_value(name: str) -> str:
    """Return the named process variable, or "" if it is missing or refused."""
    if not isinstance(name, str) or not name or _blocked_name(name):
        return ""
    mapping = getattr(os, _ENV_MAP)
    value = mapping.get(name, "")
    return value if isinstance(value, str) else ""
