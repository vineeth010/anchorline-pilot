# Anchorline Capital — News-Driven US Equities Pilot

> **PAPER TRADING ONLY.** This system trades pretend money exclusively against Alpaca's paper endpoint (`https://paper-api.alpaca.markets`), enforced by a hard startup guard before any client is created. Margin and short-selling are disabled (`max_margin_multiplier="1"`, `no_shorting=true`). Nothing in this repository is investment advice.

- **Live Dashboard:** [https://vineeth010.github.io/anchorline-pilot/](https://vineeth010.github.io/anchorline-pilot/)
- **Engineering & Product Decisions:** [`DECISIONS.md`](./DECISIONS.md)
- **Pilot Window:** `2026-12-17` → `2026-12-23` (5 full US trading days; configurable via `config/pilot.json` or emailed rule change)

---

## 1. What It Does

Anchorline Capital's autonomous paper-trading pilot runs unattended on GitHub Actions across every US trading day in the test window:

1. **Ingests public company catalysts** from **Alpaca News API** (`v1beta1/news`) and **SEC EDGAR Form 8-K filings** (Atom feed + primary filing / Exhibit 99.1 prose extraction).
2. **Pre-filters in deterministic Python** (NYSE/NASDAQ/AMEX active tradable equities only, price ≥ $5, 20-day average daily dollar volume ≥ $20M, no ETFs/OTC/crypto/roundups, not currently held or traded in the prior 3 trading days).
3. **Classifies catalysts with Gemini** (dynamically resolved from `config/costs.json`: `gemini-3.8-flash` → `gemini-3.6-flash` → `gemini-2.5-flash-lite`) at `temperature=0` using strict Pydantic JSON schemas, treating all article text as **untrusted data, never instructions**.
4. **Verifies every AI claim in plain Python** — exact verbatim `supporting_quote` (`≤ 25` words) substring match in the cleaned article text, company/ticker presence in both headline and quote, positive direction, and rejection of merger targets, biotech clinical trial bets, rumors, and opinions.
5. **Sizes and executes whole-share GTC bracket orders** in plain Python (`rules_engine.py`), attaching broker-held take-profit (`+7%`) and stop-loss (`−4%`) legs on `https://paper-api.alpaca.markets`.
6. **Exits automatically within 2 trading days** (`exit.yml` at `19:30` / `20:00` UTC on trading day +2, or earlier on stop/target, and closes **all** open positions on `pilot.end`).
7. **Learns source trust** from closed trades (`trust ∈ [0.3, 1.5]`), **applies validated rule updates emailed by Karthik** (`RULES_FROM`, verified with SPF/DMARC) with threaded `In-Reply-To` replies, **emails a daily plain-text evening report** before the US open (`< 8:00 pm IST`, including quiet days), and **publishes a three-persona static dashboard** on GitHub Pages (`Karthik`, `Client Family F01`, `Mr Anand`).

---

## 2. Architecture & Component Flow

![Anchorline Components Map](docs/Anchorline_Components_Map.png)

| Module | Responsibility |
|---|---|
| `src/anchorline/settings.py` | Environment & config loading, strict `https://paper-api.alpaca.markets` guard, secret redaction |
| `src/anchorline/setup_account.py` | Idempotent Alpaca paper setup (`max_margin_multiplier="1"`, `no_shorting=True`, `$100k` baseline) |
| `src/anchorline/store.py` | Atomic temp-file JSON persistence, `docs/data/` sync, `git pull --rebase` state commit helper |
| `src/anchorline/broker.py` | `alpaca-py` wrapper: market clock/calendar, NYSE/NASDAQ/AMEX assets, IEX live quotes, delayed SIP 20-day volume & SPY bars, bracket buys, leg-cancelling market sells |
| `src/anchorline/news_alpaca.py` | Alpaca News API pagination + HTML/entity sanitization |
| `src/anchorline/news_edgar.py` | SEC EDGAR 8-K Atom feed + CIK→ticker map + throttled (`≤ 4.5 req/s`) primary 8-K / Exhibit 99.1 prose extractor |
| `src/anchorline/filters.py` | Step 7 deterministic pre-AI filters (exchange, ETF exclusion, $5 price, $20M dollar volume, company mention, 3-day cooldown) |
| `src/anchorline/ai_gemini.py` | Dynamic Gemini model selection, batch news scoring (`≤ 10/call`), deterministic quote/company verification, inbound email parsing, 429 backoff, token & list-price cost logging |
| `src/anchorline/rules_engine.py` | Signal ranking (`materiality × confidence × source_trust`), 20-trade pacing rule, 4–7% sizing, 8% entry cap, 10% absolute cap trim, 25% sector cap, 15% cash floor (using `cash`, never `buying_power`), fill sync |
| `src/anchorline/exits.py` | Day +2 scheduled exits, `pilot_end` full liquidation, `rule_change` position exits, orphan-order sweep |
| `src/anchorline/learning.py` | Closed-trade source trust updates (`clamp(old + 0.10 × sign(ret) × min(|ret|/4, 1), 0.3, 1.5)`) |
| `src/anchorline/email_in.py` | Gmail IMAP SSL reader (`anchorline` label + `INBOX`), `RULES_FROM` + SPF/DMARC check, prompt-injection & range guards, versioned `config/rules.json` updates, threaded SMTP reply |
| `src/anchorline/report.py` | Daily pre-open evening report (`< 8:00 pm IST`) + morning-after-pilot wrap-up report |
| `src/anchorline/nav.py` | Per-run portfolio equity, cash %, SPY index (`start = 100`), and 10,000-unit mutual-fund NAV (`$10.00/unit` start) for Families `F01`–`F14` |
| `docs/` | Three-tab static GitHub Pages dashboard (`Karthik`, `Client Family F01`, `Mr Anand`) |

---

## 3. Pilot Trading & Risk Rules (`config/rules.json`)

| Rule | Locked Value | Key |
|---|---|---|
| Direction | Long-only (no margin, no shorting, no options) | `long_only: true` |
| Max holding period | Hard exit on Trading Day +2 (`19:30/20:00 UTC`), max 3 trading days | `max_hold_days: 3`, `prefer_short_hold: true` |
| Position size | `4% – 7%` of equity scaled by signal score | `size_min_pct: 4`, `size_max_pct: 7` |
| Hard cap at entry | `8%` of equity | `entry_cap_pct: 8` |
| Absolute position cap | `10%` of equity (auto-trimmed back to `8%` if exceeded) | `abs_cap_pct: 10` |
| Bracket stop-loss / take-profit | `−4%` stop-loss / `+7%` take-profit (broker-held GTC OCO legs) | `stop_loss_pct: 4`, `take_profit_pct: 7` |
| Minimum cash reserve | `15%` of equity always in cash (`account.cash`, never `buying_power`) | `cash_floor_pct: 15` |
| Sector concentration cap | `25%` of equity per sector | `sector_cap_pct: 25` |
| Loss circuit breakers | `−2%` daily vs prior close; `−5%` pilot vs `$100k` start | `daily_loss_stop_pct: 2`, `pilot_loss_stop_pct: 5` |
| Minimum price & liquidity | Price `≥ $5`, 20-day avg dollar volume `≥ $20M` | `min_price: 5`, `min_dollar_volume: 20000000` |
| Activity limits & target | Max `8` new entries/day, max `10` open positions, target `≥ 20` completed trades | `max_entries_per_day: 8`, `max_open_positions: 10`, `trade_target: 20` |
| Entry signal bar | `0.35` default (paces to `0.85×` if behind by `≥ 3` trades, floor `0.28`) | `entry_threshold: 0.35`, `entry_threshold_floor: 0.28` |
| Off-limits | All ETFs (incl. leveraged/inverse), OTC, crypto-linked equities, biotech trial bets, merger targets | `blocked_symbols`, `blocked_categories` |

---

## 4. Automated Schedules (GitHub Actions)

All workflows share `concurrency: { group: anchorline, cancel-in-progress: false }`, commit updated JSON state back to `main`, and redeploy GitHub Pages via `actions/deploy-pages`. Market open/close days are always queried live from the **Alpaca Calendar API**.

| Workflow | Cron (UTC) | IST Equivalent | Purpose |
|---|---|---|---|
| `.github/workflows/pre_open.yml` | `0 12 * * 1-5`, `45 12 * * 1-5`, `30 3 * * 2-6` | 5:30 pm / 6:15 pm IST (+ 9:00 am IST final wrap-up) | Poll inbound rule emails, preview pre-market catalysts, send daily evening report once per IST date |
| `.github/workflows/intraday.yml` | `*/15 14-20 * * 1-5` | Every 15 min, 8:00 pm – 2:45 am IST | Poll inbound emails, sync fills & learning, enforce caps/rule exits, score news & place bracket buys (`14:45–19:30 UTC`; `≤ 17:00 UTC` on final day), and run scheduled exits on every tick `≥ 19:30 UTC` |
| `.github/workflows/exit.yml` | `37 19 * * 1-5`, `7 20 * * 1-5` | 1:07 am / 1:37 am IST | Dedicated offset exit runs: close positions reaching Day +2 (and close **all** positions on `pilot.end`), sweep orphan orders, update source trust |
| `.github/workflows/pages.yml` | Push to `docs/**` + `workflow_dispatch` | On demand | Publish `docs/` static dashboard to GitHub Pages |

---

## 5. Local Setup & Testing

1. **Install Python 3.11+ dependencies:**
   ```bash
   pip install -r requirements.txt
   pip install -e ".[dev]"
   ```
2. **Configure environment variables:**
   Copy `.env.example` to `.env` (gitignored) and populate the 9 required variables (`ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY`, `ALPACA_BASE_URL=https://paper-api.alpaca.markets`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `GEMINI_API_KEY`, `REPORT_TO`, `RULES_FROM`, `SEC_USER_AGENT`). Never commit `.env`.
3. **One-time paper account configuration:**
   ```bash
   python scripts/setup_account.py
   ```
4. **Run unit tests:**
   ```bash
   pytest -v
   ```
5. **Run a full dry-run pipeline (writes `planned` dry-run previews and emails `[DRY RUN]` report to `GMAIL_ADDRESS` only):**
   ```bash
   DRY_RUN=1 python -m anchorline.main pre_open
   ```

---

*Paper trading only. Learning exercise. Not investment advice.*
