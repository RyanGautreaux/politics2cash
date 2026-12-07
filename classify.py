"""
classify.py -- turn a post into structured, checkable labels.

Two classifiers:
  1. Groq-hosted language model (needs a free Groq key). Returns strict JSON:
     which companies are named, the author's stance toward each, how intense,
     what kind of action it is, whether it is new information, and which
     market themes it pushes.
  2. Lexicon fallback (no key, no network). Finds companies from tickers.py
     and scores tone from small word lists, in the spirit of finance-specific
     dictionaries (Loughran & McDonald 2011). Cruder, but transparent.

Either way, the output is only a label. Whether it becomes a trade is decided
by signals.py, which applies the evidence-based filters.
"""

import json
import re
from typing import Optional

import requests

from .config import Config, CONFIG
from .models import Classification, CompanyMention, ThemeMention
from . import tickers

THEME_KEYS = list(CONFIG.themes.keys())

SYSTEM_PROMPT = """You label social media posts by politicians for a financial event study.
Return ONLY a JSON object with exactly these keys:
{
 "market_relevant": true|false,
 "new_information": true|false,
 "companies": [
   {"name": str, "ticker": str, "relation": "named"|"brand"|"parent_inferred"|"supplier"|"competitor",
    "stance": number -1..1, "intensity": number 0..1,
    "action": "threat"|"policy"|"contract"|"deal"|"praise_policy"|"praise"|"insult"|"mention"}
 ],
 "themes": [{"theme": one of THEMES, "strength": number 0..1}],
 "summary": str (max 20 words)
}
Rules:
- Include a company ONLY if it is publicly traded AND the post names it or one of its brands.
  "named" = the company itself; "brand" = a product or outlet it wholly owns.
  Use "parent_inferred", "supplier" or "competitor" only for links the post does not state.
- The Washington Post is private (owned by Jeff Bezos), not Amazon. Do not map it.
- ticker: the US-listed symbol if you are sure, else "".
- stance: author's attitude toward the company (-1 hostile, +1 supportive).
- intensity: how strong the language is (0 calm, 1 extreme).
- action: "threat" = threatens tariffs, bans, investigations, lost contracts, boycotts;
  "policy" = announces or demands a concrete government action affecting the firm;
  "contract"/"deal" = a government contract or business deal; "praise_policy" = praise tied
  to a concrete action (investment, factory, hiring); "praise"/"insult" = opinion only;
  "mention" = neutral.
- new_information: false if the post repeats news already public (e.g. reacting to an article,
  restating a known position or a previously announced policy). If unsure, false.
- themes: only from THEMES, only if the post clearly pushes that theme.
- market_relevant: false for rallies, personal attacks on people, polls, media complaints with no
  company or policy content.
THEMES = """ + json.dumps(THEME_KEYS)


# ----------------------------------------------------------------------------
# Groq classifier
# ----------------------------------------------------------------------------
def _clamp(x, lo, hi, default=0.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


_REL = {"named", "brand", "parent_inferred", "supplier", "competitor"}
_ACT = {"threat", "policy", "contract", "deal", "praise_policy", "praise", "insult", "mention"}


def _extract_json(text: str) -> Optional[dict]:
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text or "", re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            return None
    return None


def parse_model_output(data: dict, method: str) -> Classification:
    """Validate and clamp a model's JSON. Unknown values are coerced to the
    most conservative option, never trusted."""
    c = Classification(method=method)
    if not isinstance(data, dict):
        c.error = "unparseable model output"
        return c
    c.market_relevant = bool(data.get("market_relevant", False))
    c.new_information = bool(data.get("new_information", False))
    c.summary = str(data.get("summary", ""))[:200]
    for item in data.get("companies") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        rel = item.get("relation") if item.get("relation") in _REL else "parent_inferred"
        act = item.get("action") if item.get("action") in _ACT else "mention"
        sym = str(item.get("ticker", "")).strip().upper().lstrip("$")
        # Curated list wins over the model's guess.
        hit = tickers.lookup(name)
        if hit:
            sym, cur_rel = hit
            if rel in ("named", "brand"):
                rel = cur_rel
        if name.lower() in tickers.NOT_PUBLIC:
            continue
        if not tickers.valid_symbol_format(sym):
            sym = ""
        c.companies.append(CompanyMention(
            name=name, ticker=sym, relation=rel,
            stance=_clamp(item.get("stance"), -1, 1),
            intensity=_clamp(item.get("intensity"), 0, 1),
            action=act,
        ))
    for t in data.get("themes") or []:
        if isinstance(t, dict) and t.get("theme") in THEME_KEYS:
            c.themes.append(ThemeMention(t["theme"], _clamp(t.get("strength"), 0, 1)))
    return c


def classify_groq(text: str, api_key: str, cfg: Config = CONFIG) -> Classification:
    last_err = ""
    for model in cfg.classifier.groq_models:
        body = {
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text[:4000]},
            ],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": 1500,
        }
        if "gpt-oss" in model:
            body["reasoning_effort"] = "low"
            body["include_reasoning"] = False
        try:
            r = requests.post(
                cfg.classifier.groq_url, json=body,
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=cfg.classifier.timeout_seconds,
            )
            if r.status_code == 400:
                # Retry once with only the essentials, in case the model
                # rejects JSON mode or a reasoning option.
                for k in ("response_format", "reasoning_effort", "include_reasoning"):
                    body.pop(k, None)
                r = requests.post(cfg.classifier.groq_url, json=body,
                                  headers={"Authorization": f"Bearer {api_key}"},
                                  timeout=cfg.classifier.timeout_seconds)
            if r.status_code != 200:
                last_err = f"{model}: HTTP {r.status_code} {r.text[:160]}"
                continue
            content = r.json()["choices"][0]["message"]["content"]
            data = _extract_json(content)
            if data is None:
                last_err = f"{model}: no JSON in reply"
                continue
            return parse_model_output(data, method=f"groq:{model}")
        except Exception as e:  # network, timeout, schema
            last_err = f"{model}: {e}"
    c = classify_lexicon(text)
    c.error = "Groq failed, used lexicon. " + last_err
    return c


# ----------------------------------------------------------------------------
# Lexicon fallback
# ----------------------------------------------------------------------------
NEG = {
    "terrible", "horrible", "disgrace", "disgraceful", "boycott", "ban", "banned",
    "tariff", "tariffs", "punish", "penalty", "investigate", "investigation", "fraud",
    "corrupt", "failing", "rip-off", "ripoff", "unfair", "cancel", "cancelled",
    "out of control", "overpriced", "too expensive", "shame", "pathetic", "weak",
    "lose", "losing", "fire", "fired", "sue", "lawsuit", "antitrust", "break up",
}
POS = {
    "great", "tremendous", "fantastic", "thank", "thanks", "congratulations", "invest",
    "investing", "investment", "jobs", "hire", "hiring", "deal", "agreement",
    "build", "building", "factory", "plant", "strong", "winner", "beautiful", "buy",
}
THREAT_WORDS = {"tariff", "tariffs", "ban", "boycott", "investigate", "investigation",
                "cancel", "sue", "antitrust", "break up", "punish", "penalty"}
POLICY_PRAISE = {"invest", "investing", "investment", "jobs", "hire", "hiring",
                 "factory", "plant", "build", "building"}
THEME_WORDS = {
    # Phrases, not single words: "war" and "attack" appear in history posts,
    # memorials and insults far more often than in escalation.
    "military_escalation": ["military strike", "military strikes", "strike on", "strikes on",
                            "obliterate", "will be hit", "military action", "bombing campaign",
                            "declare war", "send troops", "armada"],
    "military_deescalation": ["ceasefire", "cease-fire", "peace deal", "peace agreement",
                              "end the war", "truce", "stop the fighting"],
    "oil_drilling_support": ["drill baby drill", "drill, baby", "energy dominance",
                             "new pipeline", "oil production", "open up drilling"],
    "tariff_escalation": ["new tariffs", "impose tariffs", "raise tariffs", "tariff of",
                          "tariffs of", "additional tariff"],
    "tariff_relief": ["pause tariffs", "tariff pause", "lower tariffs", "remove tariffs",
                      "trade deal with", "suspend tariffs"],
    "crypto_support": ["bitcoin reserve", "crypto reserve", "crypto capital",
                       "strategic bitcoin"],
}


def _count(words, text):
    t = text.lower()
    return sum(1 for w in words if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t))


_URL = re.compile(r"https?://\S+")


def classify_lexicon(text: str) -> Classification:
    c = Classification(method="lexicon")
    text = _URL.sub(" ", text)
    neg, pos = _count(NEG, text), _count(POS, text)
    total = neg + pos
    stance = 0.0 if total == 0 else (pos - neg) / total
    caps = sum(1 for w in re.findall(r"[A-Za-z]{3,}", text) if w.isupper())
    exclam = text.count("!")
    intensity = min(1.0, 0.25 * total + 0.1 * caps + 0.1 * exclam)
    action = "mention"
    if _count(THREAT_WORDS, text) and stance < 0:
        action = "threat"
    elif _count(POLICY_PRAISE, text) and stance > 0:
        action = "praise_policy"
    elif stance > 0.3:
        action = "praise"
    elif stance < -0.3:
        action = "insult"
    for name, sym, rel in tickers.find_companies(text):
        c.companies.append(CompanyMention(name=name, ticker=sym, relation=rel,
                                          stance=round(stance, 2),
                                          intensity=round(intensity, 2), action=action))
    for theme, words in THEME_WORDS.items():
        hits = _count(words, text)
        if hits:
            # one phrase = 0.5 (below the 0.6 bar), two or more = a real push
            c.themes.append(ThemeMention(theme, min(1.0, 0.3 + 0.2 * hits)))
    c.market_relevant = bool(c.companies or c.themes)
    # The lexicon cannot judge novelty. It says "not new" so that, by default,
    # lexicon-only labels never pass the new-information filter for trading.
    c.new_information = False
    c.summary = (text[:110] + "...") if len(text) > 110 else text
    return c


def classify(text: str, groq_key: Optional[str], cfg: Config = CONFIG) -> Classification:
    if groq_key:
        return classify_groq(text, groq_key, cfg)
    return classify_lexicon(text)
