"""models.py -- plain data records passed between modules."""

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import List, Optional


@dataclass
class Post:
    id: str                 # source-specific unique id
    author: str             # handle, e.g. "realDonaldTrump"
    source: str             # "truth_api", "truth_archive", "bluesky", "rss"
    text: str
    created_at: datetime    # when the author published (UTC, tz-aware)
    detected_at: datetime   # when this app first saw it (UTC, tz-aware)
    url: str = ""

    @property
    def lag_seconds(self) -> float:
        return (self.detected_at - self.created_at).total_seconds()

    def to_dict(self):
        d = asdict(self)
        d["created_at"] = self.created_at.isoformat()
        d["detected_at"] = self.detected_at.isoformat()
        d["lag_seconds"] = round(self.lag_seconds, 1)
        return d


@dataclass
class CompanyMention:
    name: str
    ticker: str = ""            # validated later against the broker
    relation: str = "named"     # named | brand | parent_inferred | supplier | competitor
    stance: float = 0.0         # -1 hostile .. +1 supportive
    intensity: float = 0.0      # 0 .. 1
    action: str = "mention"     # threat | policy | contract | deal | praise_policy | praise | insult | mention


@dataclass
class ThemeMention:
    theme: str                  # key in config.THEMES
    strength: float = 0.0       # 0 .. 1


@dataclass
class Classification:
    market_relevant: bool = False
    new_information: bool = False
    companies: List[CompanyMention] = field(default_factory=list)
    themes: List[ThemeMention] = field(default_factory=list)
    summary: str = ""
    method: str = "lexicon"     # "groq:<model>" or "lexicon"
    error: str = ""

    def to_dict(self):
        return asdict(self)


@dataclass
class MarketContext:
    """What the signal engine needs to know about one symbol right now."""
    market_open: bool
    minutes_since_open: float
    minutes_to_close: float
    price_now: Optional[float] = None
    price_at_post: Optional[float] = None
    price_before_post: Optional[float] = None   # pre_post_window_minutes earlier
    avg_dollar_volume: Optional[float] = None
    tradable: bool = True
    shortable: bool = True
    easy_to_borrow: bool = True


@dataclass
class Signal:
    rule: str                   # company_negative | company_positive | theme | fade
    symbol: str
    side: str                   # "buy" (long) or "sell" (short)
    mode: str                   # trade | observe
    post_id: str
    reasons: List[str] = field(default_factory=list)
    blocked_by: List[str] = field(default_factory=list)   # filters that failed

    @property
    def actionable(self) -> bool:
        return not self.blocked_by

    def to_dict(self):
        d = asdict(self)
        d["actionable"] = self.actionable
        return d
