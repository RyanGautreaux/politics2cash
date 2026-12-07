"""
stats.py -- is a rule's record evidence, or luck?

For each rule: number of closed trades, mean net return per trade (after the
cost model), t-statistic, hit rate, per-trade Sharpe, and the Deflated Sharpe
Ratio (Bailey & Lopez de Prado 2014), which raises the bar for every extra
rule you tried. Pure Python, no SciPy needed.
"""

import math
from statistics import NormalDist
from typing import Dict, List

_N = NormalDist()
EULER_GAMMA = 0.5772156649


def _moments(x: List[float]):
    n = len(x)
    m = sum(x) / n
    var = sum((v - m) ** 2 for v in x) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    if sd == 0 or n < 3:
        return m, sd, 0.0, 3.0
    skew = sum(((v - m) / sd) ** 3 for v in x) / n
    kurt = sum(((v - m) / sd) ** 4 for v in x) / n
    return m, sd, skew, kurt


def deflated_sharpe(sr: float, n_obs: int, skew: float, kurt: float,
                    trial_srs: List[float]) -> float:
    """Probability that the true Sharpe exceeds the best you would expect from
    len(trial_srs) unskilled trials. sr is per-observation (not annualized)."""
    n_trials = max(1, len(trial_srs))
    if n_trials > 1:
        mu = sum(trial_srs) / n_trials
        var_sr = sum((s - mu) ** 2 for s in trial_srs) / (n_trials - 1)
        sr0 = math.sqrt(max(var_sr, 0.0)) * (
            (1 - EULER_GAMMA) * _N.inv_cdf(1 - 1.0 / n_trials)
            + EULER_GAMMA * _N.inv_cdf(1 - 1.0 / (n_trials * math.e)))
    else:
        sr0 = 0.0
    if n_obs < 2:
        return 0.0
    denom = 1 - skew * sr + (kurt - 1) / 4.0 * sr * sr
    if denom <= 0:
        return 0.0
    z = (sr - sr0) * math.sqrt(n_obs - 1) / math.sqrt(denom)
    return _N.cdf(z)


def rule_report(returns_by_rule: Dict[str, List[float]], promotion) -> List[dict]:
    srs = {}
    base = {}
    for rule, r in returns_by_rule.items():
        if len(r) < 2:
            base[rule] = {"rule": rule, "n": len(r), "mean_net_pct": r[0] if r else None}
            continue
        m, sd, sk, ku = _moments(r)
        sr = m / sd if sd > 0 else 0.0
        srs[rule] = sr
        base[rule] = {
            "rule": rule, "n": len(r), "mean_net_pct": round(m, 3),
            "t_stat": round(m / (sd / math.sqrt(len(r))), 2) if sd > 0 else None,
            "hit_rate": round(sum(1 for v in r if v > 0) / len(r), 3),
            "sharpe_per_trade": round(sr, 3), "_sk": sk, "_ku": ku,
        }
    trial = list(srs.values())
    out = []
    for rule, d in base.items():
        if rule in srs:
            dsr = deflated_sharpe(srs[rule], d["n"], d.pop("_sk"), d.pop("_ku"), trial)
            d["deflated_sharpe"] = round(dsr, 3)
            d["passes_promotion_bar"] = bool(
                d["n"] >= promotion.min_events
                and (d["t_stat"] or 0) >= promotion.min_t_stat
                and dsr >= promotion.min_deflated_sharpe)
        else:
            d["deflated_sharpe"] = None
            d["passes_promotion_bar"] = False
        out.append(d)
    return sorted(out, key=lambda d: d["rule"])
