"""Hyperliquid HIP-3 (builder-deployed perp) fee schedule, tier table as published.

SOURCES (read 2026-12-09):
  * trade[XYZ] fees page: https://docs.trade.xyz/perp-mechanics/fees
      "Standard fees for all HIP-3 assets are currently 2x the usual fees on validator-operated perp markets."
      "Growth mode: all-in fees are reduced by >=90% from the standard fee rate."  (HIP-3 Fee Tiers: Growth Mode table)
      Tier 0 (14d weighted volume < $5M, no staking discount):  Standard taker 0.090% / maker 0.030%;
                                                                Growth    taker 0.0090% / maker 0.0030%.
  * Hyperliquid fees page (validator perps tier 0 = 0.045% taker / 0.015% maker; same tier thresholds):
      https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees
Growth mode is read per market from meta (universe[].growthMode == "enabled"), NOT assumed.

NOT modelled: staking discounts, referral rewards, aligned-quote discounts, maker rebates tiers, and meta's
"deployerFeeScale" (recorded on MarketSpec, value 1.0 for all xyz markets seen). The paper account is assumed to
be at volume tier 0 with no discounts, i.e. the highest published base rate. The simulator only ever places
market (taker) orders; maker fees are listed for completeness.
"""
from __future__ import annotations

from .models import MarketSpec

# percent, tiers 0..6 (14d weighted volume: 0, >5M, >25M, >100M, >500M, >2B, >7B)
STANDARD_TAKER_PCT = [0.090, 0.080, 0.070, 0.060, 0.056, 0.052, 0.048]
STANDARD_MAKER_PCT = [0.030, 0.024, 0.016, 0.008, 0.0, 0.0, 0.0]
GROWTH_TAKER_PCT = [0.0090, 0.0080, 0.0070, 0.0060, 0.0056, 0.0052, 0.0048]
GROWTH_MAKER_PCT = [0.0030, 0.0024, 0.0016, 0.0008, 0.0, 0.0, 0.0]


def fee_rates(spec: MarketSpec, tier: int = 0) -> tuple[float, float]:
    """(taker, maker) as fractions of notional."""
    if not 0 <= tier <= 6:
        raise ValueError("tier must be 0..6")
    if spec.growth_mode:
        return GROWTH_TAKER_PCT[tier] / 100.0, GROWTH_MAKER_PCT[tier] / 100.0
    return STANDARD_TAKER_PCT[tier] / 100.0, STANDARD_MAKER_PCT[tier] / 100.0
