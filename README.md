# Politics2Cash

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24955514.svg)](https://doi.org/10.5281/zenodo.24955514)

Politics2Cash reads politicians' public posts as they appear, labels each one (which companies it names, how hostile or supportive it is, whether it is new information, which market themes it pushes), and runs those labels through trading rules built from the event-study literature on presidential posts and stock prices. Orders go to Alpaca **paper trading** by default. Most rules start in **observe** mode: they are priced and journaled as hypothetical "shadow" trades, never sent to the broker, until your own record shows they work.

It is built to answer one question honestly: *is there an edge here for a retail trader, after speed and costs?* The literature says the answer is "small, short-lived, and mostly captured by faster traders," so the app is designed to find that out cheaply rather than to assume otherwise.

## What the research says, and what the app does about it

| Finding | Source | Design consequence |
|---|---|---|
| Company-specific posts move prices, volume and attention, but the effect is strongest before the 2017 inauguration and tends to reverse over the next few days. | Ge, Kurov & Wolfe (2019) | Same-day trades only, flat by the close. A next-day "fade" rule is logged for testing. |
| In about 100 presidential tweets naming a company, there is no significant average effect; strongly negative tweets lower the firm's value, supportive ones do not move it. | Brans & Scholtens (2020) | Only **strongly negative** posts trade by default (rule A). Positive posts observe (rule B). |
| A 15-tweet pre-inauguration sample showed positive and negative event-day returns that quickly evaporated. | Born, Myers & Clark (2017) | Positive effects are treated as unproven, not impossible. |
| With minute-by-minute data, tweets raise trading activity but have no lasting price effect, and attention rises *before* the tweets: they often relay news the market already had. | Machus, Mestel & Theissen (2022) | A post must be classified as **new information** to trade. |
| Trump's economy tweets mostly react to market trends that already existed. | Abdi et al. (2021) | Same filter; plus the pre-post price check below. |
| Index prices absorb macroeconomic news within about 5 milliseconds. | Chordia, Green & Kottimukkalur (2018) | A post seen more than 180 seconds after publication is never traded; the dashboard shows your real lag. |
| Order flow in oil-linked assets moved abnormally in the 30 minutes *before* some 2026 Truth Social posts. | Graham, Harrington & Chorazy (2026) | If the stock already moved 1% your way in the 30 minutes before the post, skip. |
| Individual investors pile into attention-grabbing stocks, a transient pressure. | Barber & Odean (2008) | Supports short holding periods and the observed fade rule. |
| Geopolitical risk co-moves with defense stocks over long horizons and around war onsets (Crimea 2014, Ukraine 2022). | Caldara & Iacoviello (2022); Gheorghe & Panazan (2024) | Indirect links ("war is good for Lockheed") go to **sector ETFs** (ITA), not single names, and **observe** only. |
| A pre-registered intraday test of Trump's 2026 Iran posts found no effect on ITA relative to SPY (18 events, wrong sign). | syk-v1 (2026), not peer reviewed | Same: theme rules stay in observe until your data says otherwise. |
| A hedge fund that paper-traded Trump's 2025 policy posts found no systematic profit; most posts drew no reaction at all. | The Spectator Australia (2026) | Heavy filtering; small position sizes; promotion bar below. |
| Testing many rules and keeping the best inflates its apparent Sharpe ratio. | Bailey & Lopez de Prado (2014) | Promotion requires a Deflated Sharpe Ratio of 0.95 or more. |

## The rules

| Rule | Trigger | Default |
|---|---|---|
| **A. company_negative** | Strongly negative post (stance -0.6 or lower, intensity 0.6+) naming a public company, with a concrete action: threat, policy, contract, deal | **trade** (short, same day) |
| **B. company_positive** | Same, strongly positive | observe |
| **C. theme** | Post pushes a market theme with no company named: military escalation or de-escalation (ITA), oil drilling (XLE), tariff escalation or relief (SPY), crypto support (IBIT) | observe |
| **D. fade** | Next morning, trade against a 2%+ post-driven move from the day before | observe |

Rules only trade for authors with documented evidence. Right now that is `@realDonaldTrump` alone. Anyone you add (Bluesky handles, other feeds) is "untested" and observe-only, whatever the rule says.

Every signal must also pass: market open (not the first 5 minutes, not the last 30), detection lag at most 180 seconds, not already moved 1% since the post, not moved 1% in the 30 minutes before it, price at least $5, average daily dollar volume at least $20M, shortable and easy to borrow for shorts, not on the blocked list (DJT is blocked: the author controls the company and has posted buy calls for it).

Orders are whole-share bracket orders: 5% of equity, stop-loss 1.5%, take-profit 2.5%, and a time exit 5 minutes before the close. The app only closes the shares it opened (orders are tagged `p2c-`), so anything else in your account is left alone.

**Risk limits:** at most 3 open positions and 4 new trades a day; trading halts for the day after a 3% loss; everything halts and app positions are flattened at a 10% drawdown from the high-water mark.

## Speed: why a retail bot starts behind

In mid-2026, Trump Media began selling early access to Truth Social posts to trading firms, reportedly up to $100,000 a month (The Spectator Australia, 2026). Firms paying for that see posts before any public feed. This app reads the public archive at trumpstruth.org, which in testing updated about 45 seconds after a post. The Truth Social API is tried first but usually blocks scripts. Expect a lag of 45 to 90 seconds. The 180-second limit and the priced-in check exist so the bot does not buy what fast traders are already selling.

## Promoting a rule

The journal records three kinds of trade: **live** (sent to Alpaca), **shadow** (an observe-mode signal priced as if traded), and **filtered** (a blocked signal priced anyway, so you can see whether the filters help). Each has the same cost model: 13 basis points per side for spread and slippage.

A rule is ready to move from observe to trade only when `python run.py evaluate` (or the dashboard's Rule record panel) shows all three of:

* at least 30 closed trades,
* a t-statistic of 2 or more on mean net return per trade,
* a Deflated Sharpe Ratio of 0.95 or more.

To promote it, change its line in `p2c/config.py` (`RuleModes`) from `OBSERVE` to `TRADE`. If rule A fails the same bar after 30 trades, set it to `OBSERVE`. That is a result, not a bug.

## Install and run (Windows)

1. Install Python 3.11 or newer from python.org (tick "Add to PATH").
2. In this folder: `py -m pip install -r requirements.txt`
3. Double-click **StartPolitics2Cash.bat**.
4. In the dashboard, paste your **Alpaca paper** API key and secret (alpaca.markets, Paper Trading, API Keys) and a free **Groq** key (console.groq.com). Keys stay in memory unless you tick "save to keys.py".
5. Click **Start**. Posts already in the feeds at start-up are recorded but never traded.

Without a Groq key the app uses a built-in word-list classifier. It cannot judge novelty, so it never lets a company rule trade. Use it to test the plumbing only.

Command line, same engine:

```
python run.py try "Lockheed's F-35 is out of control. We will cancel unless costs come down!"
python run.py poll
python run.py live
python run.py evaluate
python run.py backtest --posts past_posts.json --delay 60
python run.py backtest --from-journal
```

`backtest` replays past posts through the exact live logic using Alpaca's free 1-minute bars: entry one bar after a realistic detection delay, exit at stop, target or time exit, returns net of costs and adjusted for SPY (market-adjusted model, MacKinlay 1997). Results go to `data/backtest_events.csv`. Posts can be any JSON or CSV with `created_at` and `text` columns. Classifications are cached so you only pay once per post.

Tests (no keys, no network): `py -m pytest -q`

## Configuration

Every number is in `p2c/config.py` with the reason next to it. Company names and brands are mapped to tickers in `p2c/tickers.py`, plus a list of names that look tradable but are not (the Washington Post is owned by Jeff Bezos personally, not Amazon). Every ticker is also checked against Alpaca at runtime.

Groq retires models often. If the classifier starts failing, update `groq_models` in the config.

To go live with real money, set `live = True` in `AccountConfig` and use live keys. Do not do this before a rule has cleared the promotion bar on paper.

## Origins

The idea comes from Max Braun's **Trump2Cash** (2017, MIT License), which bought or shorted companies named in Trump's tweets and closed at the end of the day. Politics2Cash is a new implementation, not a fork. The differences: Truth Social and Bluesky sources instead of the retired Twitter streaming API, Alpaca instead of TradeKing, strict evidence-based filters (novelty, speed, priced-in and pre-post checks), an observe-then-promote workflow, sector ETFs for indirect links, and a built-in event study.

## References

Abdi, F., Kormanyos, E., Pelizzon, L., Getmansky Sherman, M., & Simon, Z. (2021). *A modern take on market efficiency: The impact of Trump's tweets on financial markets* (SAFE Working Paper No. 314). https://ssrn.com/abstract=3840203

Bailey, D. H., & Lopez de Prado, M. (2014). The deflated Sharpe ratio: Correcting for selection bias, backtest overfitting, and non-normality. *Journal of Portfolio Management, 40*(5), 94–107. https://doi.org/10.3905/jpm.2014.40.5.094

Barber, B. M., & Odean, T. (2008). All that glitters: The effect of attention and news on the buying behavior of individual and institutional investors. *Review of Financial Studies, 21*(2), 785–818. https://doi.org/10.1093/rfs/hhm079

Born, J. A., Myers, D. H., & Clark, W. J. (2017). Trump tweets and the efficient market hypothesis. *Algorithmic Finance, 6*(3–4), 103–109. https://doi.org/10.3233/AF-170211

Brans, H., & Scholtens, B. (2020). Under his thumb: The effect of president Donald Trump's Twitter messages on the US stock market. *PLOS ONE, 15*(3), e0229931. https://doi.org/10.1371/journal.pone.0229931

Braun, M. (2017). *Trump2Cash* [Computer software]. https://github.com/maxbbraun/trump2cash

Caldara, D., & Iacoviello, M. (2022). Measuring geopolitical risk. *American Economic Review, 112*(4), 1194–1225. https://doi.org/10.1257/aer.20191823

Chordia, T., Green, T. C., & Kottimukkalur, B. (2018). Rent seeking by low-latency traders: Evidence from trading on macroeconomic announcements. *Review of Financial Studies, 31*(12), 4650–4687. https://doi.org/10.1093/rfs/hhy025

Ge, Q., Kurov, A., & Wolfe, M. H. (2019). Do investors care about presidential company-specific tweets? *Journal of Financial Research, 42*(2), 213–242. https://doi.org/10.1111/jfir.12177

Gheorghe, C., & Panazan, O. (2024). Investigating the effect of geopolitical risk on defense companies' stock returns. *Heliyon, 10*(24), e40974. https://doi.org/10.1016/j.heliyon.2024.e40974

Graham, T., Harrington, S., & Chorazy, E. (2026). *Trump, Truth Social, and the market* [Working paper and replication package]. https://github.com/timothyjgraham/trump-truth-social-replication

Loughran, T., & McDonald, B. (2011). When is a liability not a liability? Textual analysis, dictionaries, and 10-Ks. *Journal of Finance, 66*(1), 35–65. https://doi.org/10.1111/j.1540-6261.2010.01625.x

Machus, T., Mestel, R., & Theissen, E. (2022). Heroes, just for one day: The impact of Donald Trump's tweets on stock prices. *Journal of Behavioral and Experimental Finance, 33*, 100594. https://doi.org/10.1016/j.jbef.2021.100594

MacKinlay, A. C. (1997). Event studies in economics and finance. *Journal of Economic Literature, 35*(1), 13–39.

syk-v1. (2026). *Do Trump's Truth Social posts about Iran move US defense stocks?* [Pre-registered event study]. https://github.com/syk-v1/trump-iran-defense-stocks

The Spectator Australia. (2026, August 4). Trump's posts aren't alpha. https://www.spectator.com.au/2026/08/trumps-posts-arent-alpha/

## Disclaimer

Politics2Cash is a research and education tool, not financial advice. Trading on news is risky, most active traders lose money after costs, and nothing here suggests an edge exists. It reads only public posts. Use paper trading, and never risk money you cannot afford to lose.

## Author and license

Ryan J. Gautreaux ([ORCID 0000-0002-2804-4668](https://orcid.org/0000-0002-2804-4668)). MIT License.

To cite: Gautreaux, R. J. (2026). *Politics2Cash: Evidence-filtered trading on politicians' public posts* [Computer software]. Zenodo. https://doi.org/10.5281/zenodo.24955514
