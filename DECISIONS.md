# Anchorline Capital Pilot — Technical & Product Decisions (`DECISIONS.md`)

All engineering and operational decisions made during the build are recorded here with rationale and PRD references.

## D1. Strict Paper-Only Guard (`PRD §0`, `§5`)
- `ALPACA_BASE_URL` must normalize (`rstrip("/")`) to exact `https://paper-api.alpaca.markets` (no `/v2` suffix, no live domain, no empty fallback).
- Startup verification runs before any `alpaca-py` client instantiation and raises a fatal error on any mismatch.
- `TradingClient` is additionally initialized with `paper=True` and `url_override="https://paper-api.alpaca.markets"`.

## D2. Secret Redaction & `.env.example` Policy (`PRD §0`, `§5`)
- `.env.example` in the repository contains environment variable names only (`NAME=`), with zero values.
- A redacting helper scrubs any loaded secret string (≥ 6 chars) from exception strings and logs before writing to `stdout` or `data/runs.json`.

## D3. GitHub Pages Deployment via GitHub Actions (`PRD §6`, `§15`)
- Official GitHub Pages documentation specifies that commits pushed by workflows using `GITHUB_TOKEN` do **not** trigger branch-based Pages builds.
- Instead of branch-triggered Pages builds, Pages source is set to **GitHub Actions**, and every scheduled workflow (`pre_open.yml`, `intraday.yml`, `exit.yml`) uploads `docs/` and runs `actions/deploy-pages` after committing state.
- As belt-and-suspenders, `docs/app.js` tries cache-busted `raw.githubusercontent.com/vineeth010/anchorline-pilot/main/data/*.json` first and falls back to `./data/*.json`.

## D4. Dynamic Gemini Model Resolution (`PRD §9`, `§16`)
- Because `gemini-2.5-flash` and `gemini-3.5-flash` are deprecated in Google AI Studio (Dec 2026), `config/costs.json` stores an ordered candidate list: `["gemini-3.8-flash", "gemini-3.6-flash", "gemini-2.5-flash-lite"]`.
- At startup, `ai_gemini.py` calls `client.models.list()`, selects the first available model from that ordered list for the active API key, and logs the resolved model name alongside token counts and list-price equivalents in `data/costs.json`.

## D5. Alpaca Market Data Feeds & Bracket Order Handling (`PRD §5`, `§8`, `§9`, `§11`)
- **Account config (`§5`):** `scripts/setup_account.py` sets `max_margin_multiplier="1"` and `no_shorting=True` via `TradingClient.set_account_configurations`.
- **News HTML cleaning (`§8–9`):** Alpaca News `content` contains HTML tags and entities; HTML tags are stripped and entities unescaped with normalized whitespace prior to Gemini scoring so exact `supporting_quote` substring checks work reliably.
- **Free-tier market data (`§9–10`):** Free Basic paper accounts cannot query `SIP` within the last 15 minutes, while `IEX` represents ~2–3% of consolidated US volume. We use `feed="iex"` for live `latest_ask` quotes, and `feed="sip"` with `end = now - 16 minutes` (completed daily bars) for 20-day `$20M` average dollar volume and `SPY` baseline tracking.
- **No post-fill bracket leg replacement (`§11`, founder-approved):** Bracket orders (`order_class="bracket"`, whole shares, `time_in_force="gtc"`) keep the `take_profit` (+7%) and `stop_loss` (−4%) prices computed from `latest_ask` at submission. We do not replace `held` child legs after fill so broker OCO linkage is never broken or rejected with HTTP 422.

## D6. Simplified Time-Based Exit Rule (`PRD §11`, founder-approved)
- Every open position is sold at the latest during the exit window (`exit.yml` at `19:30` / `20:00` UTC) on **trading day +2** after entry (or `trading day +1` if Karthik tightens `max_hold_days` to `1` via email), and **all** open positions are closed on `pilot.end`.
- Broker-held stop-loss (−4%) and take-profit (+7%) legs can close positions earlier at any point intraday. No day +3 hold window is used, guaranteeing strict compliance with the 3-trading-day holding rule under both calendar-day and elapsed-hour interpretations.

## D7. Final Post-Pilot Report Schedule (`PRD §6`, `§14`, founder-approved)
- Because the US market close on `pilot.end` (`2026-12-23`) finishes at `02:30` am IST on `2026-12-24`, `pre_open.yml` adds cron `30 3 * * 2-6` UTC (`09:00` am IST) and permits execution on the morning after `pilot.end` solely to sync final fills and send the one-time full-pilot wrap-up report.

## D8. News Source Build Priority (`PRD §8`, `§20`, founder-approved)
- Alpaca News API is built and verified end-to-end first; SEC EDGAR 8-K Atom feed + primary filing/Exhibit 99.1 prose extraction (throttled ≤ 5 req/s with `SEC_USER_AGENT`) is added as priority 2 after the core pipeline and test suite pass.

## D9. Shared Mailbox Privacy & Historical Unread Guard (`PRD §13`)
- Because `vineethj.pis@gmail.com` is an active mailbox (~18.9k existing messages in `INBOX`), `email_in.py` restricts IMAP queries to `SINCE 16-Dec-2026`.
- Every email in the `anchorline` label and every email in `INBOX` from `RULES_FROM` is processed unconditionally. For non-`RULES_FROM` senders in `INBOX`, only messages mentioning pilot/trading terms (`anchorline`, `pilot`, `rule`, `trade`, `portfolio`, `stock`, `cap`, etc.) are logged as `rejected_sender`, preventing unrelated personal emails from ever being marked `\Seen` or committed to `data/emails.json` in the public repository.

## D10. Concurrency Group Collision Fix & Redundant Intraday Exits (`PRD §6`, `§11`, founder-approved)
- All scheduled workflows share `concurrency: { group: anchorline, cancel-in-progress: false }`. Because GitHub Actions retains only one *pending* run per concurrency group (cancelling an older pending run if a third queues while one is active), firing `intraday.yml` (`*/15`) and `exit.yml` on the same `:30` / `:00` minute could cancel a queued `exit.yml` run.
- **Two-part fix:**
  1. `intraday` (`main.py`) now executes the full idempotent `run_scheduled_exits` + `apply_learning_from_closed_trades` sweep on **every** intraday tick at or after `19:30 UTC` (`19:30`, `19:45`, `20:00`, `20:15`, `20:30`, `20:45 UTC`), so Day +2 and `pilot_end` exits run even if `exit.yml` is skipped or cancelled.
  2. `exit.yml` crons are offset to `"37 19 * * 1-5"` and `"7 20 * * 1-5"` (`19:37` and `20:07` UTC) so they never share a trigger minute with `intraday.yml`.


