"""
tickers.py -- company names and brands -> stock symbols.

Why a curated list instead of trusting the model's guess: the classic failure
of name-to-ticker bots is mapping a name to the wrong security (a private
company, a brand owned by someone else, a delisted stock). Every symbol is
ALSO checked against the broker at runtime (tradable, and shortable for shorts),
so an out-of-date entry here is rejected, not traded.

Edit freely. Keys are lower-case names as they appear in posts.
"""

import re
from typing import Dict, List, Tuple

# name or brand -> (symbol, relation). "brand" = wholly owned product/brand.
ALIASES: Dict[str, Tuple[str, str]] = {
    # Big tech and media
    "amazon": ("AMZN", "named"),
    "apple": ("AAPL", "named"),
    "iphone": ("AAPL", "brand"),
    "microsoft": ("MSFT", "named"),
    "google": ("GOOGL", "named"),
    "alphabet": ("GOOGL", "named"),
    "youtube": ("GOOGL", "brand"),
    "meta": ("META", "named"),
    "facebook": ("META", "brand"),
    "instagram": ("META", "brand"),
    "nvidia": ("NVDA", "named"),
    "intel": ("INTC", "named"),
    "tesla": ("TSLA", "named"),
    "netflix": ("NFLX", "named"),
    "disney": ("DIS", "named"),
    "abc news": ("DIS", "brand"),
    "comcast": ("CMCSA", "named"),
    "nbc": ("CMCSA", "brand"),
    "msnbc": ("CMCSA", "brand"),
    "fox news": ("FOXA", "brand"),
    "new york times": ("NYT", "named"),
    "warner bros": ("WBD", "named"),
    "cnn": ("WBD", "brand"),
    # Defense and aerospace
    "lockheed": ("LMT", "named"),
    "lockheed martin": ("LMT", "named"),
    "f-35": ("LMT", "brand"),
    "boeing": ("BA", "named"),
    "air force one": ("BA", "brand"),
    "raytheon": ("RTX", "named"),
    "rtx": ("RTX", "named"),
    "northrop": ("NOC", "named"),
    "northrop grumman": ("NOC", "named"),
    "general dynamics": ("GD", "named"),
    "palantir": ("PLTR", "named"),
    # Autos and industrials
    "general motors": ("GM", "named"),
    "ford": ("F", "named"),
    "toyota": ("TM", "named"),
    "harley-davidson": ("HOG", "named"),
    "harley davidson": ("HOG", "named"),
    "carrier": ("CARR", "named"),
    "caterpillar": ("CAT", "named"),
    "deere": ("DE", "named"),
    "john deere": ("DE", "named"),
    # Retail and consumer
    "walmart": ("WMT", "named"),
    "target": ("TGT", "named"),
    "macy's": ("M", "named"),
    "coca-cola": ("KO", "named"),
    "coke": ("KO", "brand"),
    "pepsi": ("PEP", "named"),
    "mattel": ("MAT", "named"),
    "nike": ("NKE", "named"),
    "starbucks": ("SBUX", "named"),
    "anheuser-busch": ("BUD", "named"),
    "bud light": ("BUD", "brand"),
    # Energy
    "exxon": ("XOM", "named"),
    "exxonmobil": ("XOM", "named"),
    "chevron": ("CVX", "named"),
    # Finance
    "jpmorgan": ("JPM", "named"),
    "jp morgan": ("JPM", "named"),
    "bank of america": ("BAC", "named"),
    "goldman sachs": ("GS", "named"),
    "wells fargo": ("WFC", "named"),
    "citi": ("C", "named"),
    "citigroup": ("C", "named"),
    # Health
    "pfizer": ("PFE", "named"),
    "moderna": ("MRNA", "named"),
    "eli lilly": ("LLY", "named"),
    "novo nordisk": ("NVO", "named"),
    "unitedhealth": ("UNH", "named"),
    "cvs": ("CVS", "named"),
}

# Names that look tradable but are not (or are not what they seem). A post
# about these produces no company signal.
NOT_PUBLIC: List[str] = [
    "washington post",   # private, owned by Jeff Bezos personally, NOT Amazon
    "twitter", "x corp", "spacex", "openai", "truth social",
    "u.s. steel", "us steel",   # acquired by Nippon Steel in 2025
    "nordstrom",                 # taken private in 2025
]

_TICKER_RE = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")


def valid_symbol_format(sym: str) -> bool:
    return bool(sym) and bool(_TICKER_RE.match(sym))


def _pattern(name: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])", re.I)


_PATTERNS = sorted(((n, _pattern(n)) for n in ALIASES), key=lambda x: -len(x[0]))
_NOT_PUBLIC_PATTERNS = [_pattern(n) for n in NOT_PUBLIC]
_CASHTAG = re.compile(r"\$([A-Z]{1,5})\b")


def find_companies(text: str) -> List[Tuple[str, str, str]]:
    """Return [(matched_name, symbol, relation)] found in text, longest names
    first, one entry per symbol. Cashtags ($XYZ) count as 'named'."""
    found = {}
    masked = text
    for np_pat in _NOT_PUBLIC_PATTERNS:
        masked = np_pat.sub(" ", masked)
    for name, pat in _PATTERNS:
        if pat.search(masked):
            sym, rel = ALIASES[name]
            if sym not in found:
                found[sym] = (name, sym, rel)
            masked = pat.sub(" ", masked)
    for m in _CASHTAG.finditer(text):
        sym = m.group(1)
        if sym not in found:
            found[sym] = ("$" + sym, sym, "named")
    return list(found.values())


def lookup(name: str):
    """Exact alias lookup; returns (symbol, relation) or None."""
    key = (name or "").strip().lower()
    if key in NOT_PUBLIC:
        return None
    return ALIASES.get(key)
