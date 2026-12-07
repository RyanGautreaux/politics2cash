"""
config.py -- every threshold Politics2Cash uses, with the reason for each.

The design rule: a number lives here only if it can be traced to a finding in
the literature (cited by author and year; full references in README.md) or to
a stated, conservative engineering choice. Change numbers here, not in code.

NOTHING trades real money unless AccountConfig.live is True AND live keys are
set. The whole system defaults to PAPER, and most rules default to OBSERVE
(logged as hypothetical "shadow" trades, never sent to the broker) until your
own logged results justify promoting them. See README, "Promoting a rule".
"""

from dataclasses import dataclass, field
from typing import Dict, List


# ----------------------------------------------------------------------------
# ACCOUNT / MODE
# ----------------------------------------------------------------------------
@dataclass
class AccountConfig:
    # PAPER by default. Paper and live run the same code; only the endpoint
    # changes. Going live is a deliberate edit of this line plus live keys.
    live: bool = False


# ----------------------------------------------------------------------------
# WHO WE LISTEN TO
# ----------------------------------------------------------------------------
@dataclass
class AuthorProfile:
    name: str
    # "documented": peer-reviewed event studies exist for this author's posts
    #   about named companies (Born et al. 2017; Ge, Kurov & Wolfe 2019;
    #   Brans & Scholtens 2020; Machus, Mestel & Theissen 2022).
    # "untested": no such evidence. Every rule for this author is forced to
    #   OBSERVE no matter what the rule's own mode says.
    evidence: str = "untested"


AUTHORS: Dict[str, AuthorProfile] = {
    "realDonaldTrump": AuthorProfile("Donald J. Trump", evidence="documented"),
}


@dataclass
class SourceConfig:
    # Public archive RSS of Truth Social posts. Free, reliable, but it adds
    # delay versus the platform itself. The dashboard shows the measured lag.
    truth_archive_rss: str = "https://trumpstruth.org/feed"

    # Truth Social's own Mastodon-style API. Often blocked for scripts; tried
    # first, and the app falls back to the archive when it fails.
    truth_api_enabled: bool = True
    truth_account_id: str = "107780257626128497"   # @realDonaldTrump

    # Bluesky handles to follow (public API, no key). Empty by default. Anyone
    # added here is "untested" unless you add them to AUTHORS with evidence.
    bluesky_handles: List[str] = field(default_factory=list)

    # Any other RSS feeds: {"feed url": "author label"}.
    extra_rss: Dict[str, str] = field(default_factory=dict)

    # Seconds between polls. Faster polling does not beat firms paying for
    # early access (see README, "Speed"); 20s keeps load polite.
    poll_seconds: int = 20


# ----------------------------------------------------------------------------
# CLASSIFIER
# ----------------------------------------------------------------------------
@dataclass
class ClassifierConfig:
    # Groq model IDs, tried in order. Groq retires models often (Llama 3.3 70B
    # was shut down in August 2026), so keep this list current. If every model
    # fails, the app falls back to the built-in lexicon classifier.
    # Both are Groq "production" models as of December 2026. They reason
    # before answering; classify.py asks for low reasoning effort to stay fast.
    groq_models: List[str] = field(default_factory=lambda: [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    ])
    groq_url: str = "https://api.groq.com/openai/v1/chat/completions"
    timeout_seconds: int = 20


# ----------------------------------------------------------------------------
# RULES -- what can produce a signal, and whether it trades or only observes
# ----------------------------------------------------------------------------
TRADE = "trade"
OBSERVE = "observe"
OFF = "off"


@dataclass
class RuleModes:
    # A. Strongly negative post that names a company -> short, same day.
    # The one effect that survives in the larger sample: strongly negative
    # posts reduce the named firm's value; supportive ones do not move it
    # significantly (Brans & Scholtens 2020). Effects are short-lived (Ge et al.
    # 2019; Machus et al. 2022), so the trade is flat by the close.
    company_negative: str = TRADE

    # B. Strongly positive post that names a company -> long, same day.
    # Positive effects appear in a 15-post pre-inauguration sample (Born et al.
    # 2017) but not in the 100-post presidential sample (Brans & Scholtens
    # 2020). Evidence is mixed, so it observes by default.
    company_positive: str = OBSERVE

    # C. Theme posts with no company named (war, energy, tariffs, crypto)
    # mapped to sector ETFs. Geopolitical risk co-moves with defense stocks
    # over long horizons (Gheorghe & Panazan 2024), but a pre-registered
    # intraday test of Iran posts on ITA found no effect (2026, see README).
    # Weak and conflicting evidence -> observe.
    theme: str = OBSERVE

    # D. Fade: trade AGAINST yesterday's large post-driven move at the next
    # open. Ge et al. (2019) report the initial impact tends to reverse over
    # the following days; attention-driven retail buying is transient
    # (Barber & Odean 2008). Plausible but untested here -> observe.
    fade: str = OBSERVE


# ----------------------------------------------------------------------------
# SIGNAL FILTERS
# ----------------------------------------------------------------------------
@dataclass
class SignalConfig:
    # Stance runs -1 (hostile) to +1 (supportive); intensity 0 to 1.
    # Only STRONG sentiment counts (Brans & Scholtens 2020 found effects only
    # for strongly negative posts).
    min_abs_stance: float = 0.6
    min_intensity: float = 0.6

    # Only actions plausibly tied to firm value: threats, policy against or
    # for the firm, deals, contracts. Plain mentions and insults about
    # coverage are excluded.
    tradable_actions: List[str] = field(default_factory=lambda: [
        "threat", "policy", "contract", "deal", "praise_policy",
    ])

    # Skip posts that only repeat known information. Machus et al. (2022)
    # find abnormal attention BEFORE the tweets, i.e. tweets often relay news
    # the market already had.
    require_new_information: bool = True

    # SPEED. Index prices absorb news in milliseconds (Chordia, Green &
    # Kottimukkalur 2018), and Trump Media sells early post access to firms
    # (2026). If we see a post more than this many seconds after it was
    # published, we assume the move is gone and do not trade.
    max_detection_lag_seconds: int = 180

    # PRICED-IN GUARD. If the stock already moved this much in the signal's
    # direction since the post, skip: we would be buying the top.
    max_move_since_post_pct: float = 1.0

    # PRE-POST GUARD. Graham, Harrington & Chorazy (2026) document order flow
    # moving BEFORE some posts. If the stock moved this much in the signal's
    # direction in the 30 minutes before the post, someone was early; skip.
    max_move_before_post_pct: float = 1.0
    pre_post_window_minutes: int = 30

    # Market-hours window. No entries in the first 5 minutes (opening auction
    # noise) or when fewer than 30 minutes remain (no room for the effect).
    skip_first_minutes: int = 5
    min_minutes_before_close: int = 30

    # Same-day exit. Braun's original Trump2Cash closed at the close; the
    # literature says effects do not last ("heroes, just for one day").
    exit_minutes_before_close: int = 5

    # Fade rule trigger: the event-day move in the post's direction must be
    # at least this large to fade it the next morning.
    fade_min_event_move_pct: float = 2.0


# ----------------------------------------------------------------------------
# THEMES (rule C): theme label from the classifier -> ETF and direction.
# +1 = long when the post pushes the theme, -1 = short. ETFs, not single
# names: an indirect link ("war is good for Lockheed") is spread across many
# firms, so a basket is the honest expression of it.
# ----------------------------------------------------------------------------
THEMES: Dict[str, Dict] = {
    "military_escalation": {"symbol": "ITA", "direction": +1},
    "military_deescalation": {"symbol": "ITA", "direction": -1},
    "oil_drilling_support": {"symbol": "XLE", "direction": +1},
    "tariff_escalation": {"symbol": "SPY", "direction": -1},
    "tariff_relief": {"symbol": "SPY", "direction": +1},
    "crypto_support": {"symbol": "IBIT", "direction": +1},
}


# ----------------------------------------------------------------------------
# RISK
# ----------------------------------------------------------------------------
@dataclass
class RiskConfig:
    # Fraction of equity per position. Small on purpose: this is a test of
    # whether an edge exists, not a bet that it does.
    max_position_pct: float = 0.05
    max_concurrent_positions: int = 3
    max_new_trades_per_day: int = 4

    # Bracket exits on every live/paper order.
    stop_loss_pct: float = 1.5
    take_profit_pct: float = 2.5

    # Halt for the day after this loss from the day's starting equity.
    daily_loss_halt_pct: float = 3.0
    # Halt everything (and flatten app positions) at this drawdown from the
    # high-water mark. The single most important line in this file.
    max_drawdown_halt_pct: float = 10.0

    # Liquidity floor: thin stocks gap and slip on news.
    min_price: float = 5.0
    min_avg_dollar_volume: float = 20_000_000.0

    # Never trade these. DJT: the author controls the company and has posted
    # buy calls for it, and it trades with extreme volatility.
    blocked_symbols: List[str] = field(default_factory=lambda: ["DJT"])


# ----------------------------------------------------------------------------
# COSTS (used for shadow trades and the event study)
# ----------------------------------------------------------------------------
@dataclass
class CostConfig:
    # News minutes have wider spreads and more slippage than quiet minutes.
    # Overestimate: optimistic costs are how backtests lie.
    half_spread_bps: float = 5.0
    slippage_bps: float = 8.0

    def round_trip_bps(self) -> float:
        return 2.0 * (self.half_spread_bps + self.slippage_bps)


# ----------------------------------------------------------------------------
# PROMOTION BAR (rule observe -> trade). Reported by `run.py evaluate`.
# ----------------------------------------------------------------------------
@dataclass
class PromotionConfig:
    min_events: int = 30
    min_t_stat: float = 2.0
    # Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014) corrects for the
    # number of rules tried. Below 0.95 = likely the luckiest of your trials.
    min_deflated_sharpe: float = 0.95


@dataclass
class Config:
    account: AccountConfig = field(default_factory=AccountConfig)
    sources: SourceConfig = field(default_factory=SourceConfig)
    classifier: ClassifierConfig = field(default_factory=ClassifierConfig)
    rules: RuleModes = field(default_factory=RuleModes)
    signal: SignalConfig = field(default_factory=SignalConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    cost: CostConfig = field(default_factory=CostConfig)
    promotion: PromotionConfig = field(default_factory=PromotionConfig)
    themes: Dict[str, Dict] = field(default_factory=lambda: dict(THEMES))
    authors: Dict[str, AuthorProfile] = field(default_factory=lambda: dict(AUTHORS))


CONFIG = Config()
