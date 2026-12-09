"""Re-generate the market-class map in config/universe.yaml from the live xyz meta + trade[XYZ]'s public spec docs.

Classification is FAIL-CLOSED: a market is only 'single_stock' if the docs describe it as 1 share / ADS / ordinary
share of an operating company. Anything the docs do not describe is 'unclassified' and is never tradable.
Usage: python scripts/gen_universe_classes.py   (prints YAML to stdout; review, then paste/merge into config/universe.yaml)
"""
import re
import sys

import requests
import yaml

from hltrader.marketdata import HyperliquidInfoClient

DOCS = "https://docs.trade.xyz/llms-full.txt"
COMMODITY = {"BRENTOIL", "CL", "HO", "NATGAS", "GOLD", "SILVER", "COPPER", "PLATINUM", "PALLADIUM", "ALUMINIUM", "URANIUM",
             "CORN", "WHEAT", "TTF"}
FX = {"JPY", "EUR", "GBP", "KRW", "DXY"}
INDEX = {"XYZ100", "SP500", "JP225", "KR200", "NIFTY", "IBOV", "VIX", "VOL"}
CRYPTO_TREASURY = {"MSTR", "BMNR", "PURRDAT"}


def classify(name: str, desc: str):
    if name in COMMODITY:
        return "commodity", "n/a"
    if name in FX:
        return "fx", "n/a"
    if name in INDEX or re.search(r"\bindex\b", desc[:90], re.I) and "share" not in desc[:20]:
        return "index", "n/a"
    if re.search(r"pre-IPO", desc, re.I):
        return "pre_ipo", "US"
    if name in CRYPTO_TREASURY:
        return "crypto_treasury", "US"
    if re.search(r"\bETF\b|\bfund\b|Bull 3X|Bear 3X|Daily .* ETF", desc, re.I):
        return "etf", "US"
    if "Preferred Stock" in desc:
        return "preferred", "US"
    if "closed-end" in desc:
        return "fund", "US"
    m = re.search(r"\((Nasdaq|NYSE|Cboe BZX|NYSE Arca)[^)]*\)", desc)
    if m and re.search(r"common stock|ADS|ordinary share|registered ordinary", desc):
        return "single_stock", "US"
    if re.search(r"\((KRX|TSE|HKEX|SSE|TWSE)", desc) or "KRW price" in desc:
        return "single_stock", "foreign"
    return "unclassified", "unknown"


def session_of(desc: str) -> str:
    if "24/5" in desc:
        return "equity_24_5"
    if "Monday 9:30 AM ET to Friday 4:00 PM ET" in desc:
        return "equity_mon_fri_rth"
    return "unknown"


def main():
    text = requests.get(DOCS, timeout=30).text
    rows = {}
    # The docs ship an HTML table: <tr data-market-coin="xyz:NVDA"> ... <td>NVDA references 1 share of ...</td>
    for m in re.finditer(r'<tr data-market-coin="(xyz:[^"]+)">(.*?)</tr>', text, re.S):
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2)))
        rows[m.group(1).split(":")[1]] = plain
    for m in re.finditer(r"^(\S+) oracle price tracks the USD value of 1 common share of (.{0,60})", text, re.M):
        rows.setdefault(m.group(1), "1 common share (KRX) KRW price " + m.group(2))
    specs = HyperliquidInfoClient().market_specs("xyz")
    out = {}
    for sym in sorted(specs):
        name = sym.split(":")[1]
        cls, listing = classify(name, rows.get(name, ""))
        out[sym] = [cls, listing, session_of(rows.get(name, ""))]
    yaml.safe_dump({"classes": out}, sys.stdout, sort_keys=True, default_flow_style=None, width=140)


if __name__ == "__main__":
    main()
