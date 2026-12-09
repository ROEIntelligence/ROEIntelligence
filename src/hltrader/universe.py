"""Universe builder: live API markets + config/universe.yaml filter -> tradable single-stock whitelist.

The live API tells us which markets exist and how liquid they are (meta + day notional volume). The config tells us what
each market IS (single stock / ETF / index / commodity / FX / pre-IPO ...) because the API has no such field. The filter is
fail-closed: unknown class, unknown sector, unmodeled session schedule or non-US listing all exclude a market.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class UniverseResult:
    selected: list = field(default_factory=list)
    excluded: dict = field(default_factory=dict)      # symbol -> reason


def build_universe(specs: dict, ucfg: dict) -> UniverseResult:
    flt = ucfg.get("filter", {})
    classes, sectors = ucfg.get("classes", {}), ucfg.get("sectors", {})
    bench = ucfg.get("benchmark")
    res = UniverseResult()
    candidates = []
    for sym, sp in specs.items():
        info = classes.get(sym)
        reason = None
        if sym == bench:
            reason = "benchmark only (never traded)"
        elif info is None or info[0] == "unclassified":
            reason = "unclassified (docs do not describe it; fail-closed)"
        elif info[0] not in flt.get("allowed_classes", []):
            reason = f"market class {info[0]} not allowed"
        elif info[1] not in flt.get("allowed_listings", []):
            reason = f"listing {info[1]} not allowed"
        elif info[2] not in flt.get("allowed_sessions", []):
            reason = f"session schedule {info[2]} not modeled"
        elif sym in (flt.get("exclude_symbols") or {}):
            reason = "manual exclusion: " + flt["exclude_symbols"][sym]
        elif sp.delisted:
            reason = "delisted"
        elif flt.get("require_sector", True) and sym not in sectors:
            reason = "no sector mapping (needed for the per-sector cap)"
        elif sp.day_ntl_vlm < flt.get("min_day_volume_usd", 0):
            reason = f"24h volume {sp.day_ntl_vlm / 1e6:.1f}M below minimum {flt.get('min_day_volume_usd', 0) / 1e6:.0f}M"
        if reason:
            res.excluded[sym] = reason
        else:
            candidates.append(sp)
    candidates.sort(key=lambda s: -s.day_ntl_vlm)
    n = int(flt.get("max_markets", len(candidates)))
    res.selected = [s.symbol for s in candidates[:n]]
    for s in candidates[n:]:
        res.excluded[s.symbol] = f"below top {n} by 24h volume"
    return res
