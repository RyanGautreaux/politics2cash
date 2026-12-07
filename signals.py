"""
signals.py -- the decision logic, as a pure function you can test.

evaluate() takes a post, its classification and a market snapshot per symbol,
and returns every candidate Signal with the list of filters it failed. A
signal reaches the broker only if (a) it failed no filter and (b) its rule's
mode is TRADE and the author's evidence is "documented". Everything else is
logged as an OBSERVE (shadow) trade so the rule can be evaluated later.

Nothing in here touches the network. See tests/test_signals.py.
"""

from typing import Callable, Dict, List, Optional

from .config import Config, CONFIG, OBSERVE, OFF
from .models import Classification, MarketContext, Post, Signal


def _pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return 100.0 * (a - b) / b


def _common_filters(sig: Signal, post: Post, ctx: Optional[MarketContext],
                    cfg: Config, check_lag: bool = True) -> None:
    s, r = cfg.signal, cfg.risk
    if sig.symbol in r.blocked_symbols:
        sig.blocked_by.append(f"{sig.symbol} is on the blocked list")
    if check_lag and post.lag_seconds > s.max_detection_lag_seconds:
        sig.blocked_by.append(
            f"seen {post.lag_seconds:.0f}s after posting (max {s.max_detection_lag_seconds}s): "
            "fast traders have already acted")
    if ctx is None:
        sig.blocked_by.append("no market data for symbol")
        return
    if not ctx.market_open:
        sig.blocked_by.append("market closed")
    else:
        if ctx.minutes_since_open < s.skip_first_minutes:
            sig.blocked_by.append("inside first minutes of the session")
        if ctx.minutes_to_close < s.min_minutes_before_close:
            sig.blocked_by.append("too close to the close")
    if not ctx.tradable:
        sig.blocked_by.append("not tradable at broker")
    if sig.side == "sell" and not (ctx.shortable and ctx.easy_to_borrow):
        sig.blocked_by.append("not easy to borrow for a short")
    if ctx.price_now is not None and ctx.price_now < r.min_price:
        sig.blocked_by.append(f"price below ${r.min_price:.0f}")
    if ctx.avg_dollar_volume is not None and ctx.avg_dollar_volume < r.min_avg_dollar_volume:
        sig.blocked_by.append("too illiquid")
    direction = 1 if sig.side == "buy" else -1
    since = _pct(ctx.price_now, ctx.price_at_post)
    if since is not None and direction * since >= s.max_move_since_post_pct:
        sig.blocked_by.append(
            f"already moved {since:+.2f}% since the post (priced in)")
    before = _pct(ctx.price_at_post, ctx.price_before_post)
    if before is not None and direction * before >= s.max_move_before_post_pct:
        sig.blocked_by.append(
            f"moved {before:+.2f}% in the {s.pre_post_window_minutes} min BEFORE the post "
            "(someone was early)")


def _mode_for(rule_mode: str, post: Post, cfg: Config) -> str:
    if rule_mode == OFF:
        return OFF
    prof = cfg.authors.get(post.author)
    if prof is None or prof.evidence != "documented":
        return OBSERVE
    return rule_mode


def evaluate(post: Post, cls: Classification,
             context_for: Callable[[str], Optional[MarketContext]],
             cfg: Config = CONFIG) -> List[Signal]:
    """Return candidate signals for one post.

    context_for(symbol) -> MarketContext or None. Injected so tests and the
    event study can supply historical snapshots.
    """
    s = cfg.signal
    out: List[Signal] = []

    # ---- Rules A and B: a company named in the post -------------------------
    for co in cls.companies:
        if not co.ticker:
            continue
        if abs(co.stance) < s.min_abs_stance:
            continue                               # not strong: no candidate at all
        negative = co.stance < 0
        rule = "company_negative" if negative else "company_positive"
        mode = _mode_for(getattr(cfg.rules, rule), post, cfg)
        if mode == OFF:
            continue
        sig = Signal(rule=rule, symbol=co.ticker, side="sell" if negative else "buy",
                     mode=mode, post_id=post.id,
                     reasons=[f"{co.name}: stance {co.stance:+.2f}, intensity "
                              f"{co.intensity:.2f}, action {co.action}, relation {co.relation}"])
        if co.intensity < s.min_intensity:
            sig.blocked_by.append(f"intensity {co.intensity:.2f} below {s.min_intensity}")
        if co.action not in s.tradable_actions:
            sig.blocked_by.append(f"action '{co.action}' is opinion, not a firm-value event")
        if co.relation not in ("named", "brand"):
            # Indirect links are a different, weaker hypothesis: observe only.
            sig.mode = OBSERVE
            sig.reasons.append("indirect link, observe only")
        if s.require_new_information and not cls.new_information:
            sig.blocked_by.append("repeats known information")
        _common_filters(sig, post, context_for(co.ticker), cfg)
        out.append(sig)

    # ---- Rule C: themes -> sector ETFs ---------------------------------------
    mode_c = _mode_for(cfg.rules.theme, post, cfg)
    if mode_c != OFF:
        for th in cls.themes:
            spec = cfg.themes.get(th.theme)
            if not spec or th.strength < s.min_intensity:
                continue
            side = "buy" if spec["direction"] > 0 else "sell"
            sig = Signal(rule="theme", symbol=spec["symbol"], side=side, mode=mode_c,
                         post_id=post.id,
                         reasons=[f"theme {th.theme} (strength {th.strength:.2f})"])
            if s.require_new_information and not cls.new_information:
                sig.blocked_by.append("repeats known information")
            _common_filters(sig, post, context_for(spec["symbol"]), cfg)
            out.append(sig)

    # De-duplicate: one signal per (symbol, side), keep the least-blocked.
    best: Dict[tuple, Signal] = {}
    for sig in out:
        k = (sig.symbol, sig.side)
        if k not in best or len(sig.blocked_by) < len(best[k].blocked_by):
            best[k] = sig
    # Opposing signals on the same symbol cancel: ambiguity is not an edge.
    syms: Dict[str, List[Signal]] = {}
    for sig in best.values():
        syms.setdefault(sig.symbol, []).append(sig)
    final = []
    for sym, sigs in syms.items():
        if len(sigs) > 1:
            for sig in sigs:
                sig.blocked_by.append("conflicting directions in the same post")
        final.extend(sigs)
    return final


def fade_signal(event_rule: str, symbol: str, event_side: str, event_move_pct: float,
                post_id: str, ctx: Optional[MarketContext],
                cfg: Config = CONFIG) -> Optional[Signal]:
    """Rule D: next-morning trade against a large post-driven move.

    event_side is the side the original signal took; event_move_pct is the
    symbol's move in that direction from the post to the close.
    """
    mode = cfg.rules.fade
    if mode == OFF or event_move_pct < cfg.signal.fade_min_event_move_pct:
        return None
    side = "sell" if event_side == "buy" else "buy"
    sig = Signal(rule="fade", symbol=symbol, side=side, mode=mode, post_id=post_id,
                 reasons=[f"fading a {event_move_pct:.1f}% move from {event_rule}"])
    if ctx is None or not ctx.market_open:
        sig.blocked_by.append("market closed")
    elif side == "sell" and not (ctx.shortable and ctx.easy_to_borrow):
        sig.blocked_by.append("not easy to borrow for a short")
    if symbol in cfg.risk.blocked_symbols:
        sig.blocked_by.append(f"{symbol} is on the blocked list")
    return sig
