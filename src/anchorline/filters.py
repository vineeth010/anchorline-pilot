"""Step 7 pre-AI code filters for news items (PRD §9)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence

from anchorline.broker import AssetInfo, SymbolMarketStats, to_ny_date, trading_days_elapsed
from anchorline.news_alpaca import NewsItem, parse_utc_iso

_CORP_SUFFIX_RE = re.compile(
    r"\b("
    r"incorporated|inc|corporation|corp|company|co|limited|ltd|plc|holdings|holding|"
    r"group|common\s+stock|ordinary\s+shares|class\s+[a-c]|series\s+[a-z0-9]+|"
    r"american\s+depositary\s+shares|ads|adr|s\.a\.|n\.v\.|ag|se|the"
    r")\.?\b",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-zA-Z0-9\s]+")


def extract_core_company_name(asset_name: str) -> str:
    """Extract distinctive core company name from Alpaca asset description."""
    if not asset_name:
        return ""
    # Drop trailing share-class descriptions after comma or dash
    base = asset_name.split(" - ")[0].split(",")[0]
    cleaned = _NON_ALNUM_RE.sub(" ", base)
    cleaned = _CORP_SUFFIX_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def text_mentions_company_or_ticker(text: str, symbol: str, asset_name: str) -> bool:
    """Return True if text mentions the ticker (exact word boundary) or core company name."""
    if not text:
        return False
    # Exact uppercase ticker token (e.g., AAPL, (AAPL), NASDAQ:AAPL)
    if len(symbol) >= 2 and re.search(rf"\b{re.escape(symbol.upper())}\b", text):
        return True
    # Case-insensitive ticker match for >= 3-letter symbols
    if len(symbol) >= 3 and re.search(rf"\b{re.escape(symbol)}\b", text, re.IGNORECASE):
        return True

    core = extract_core_company_name(asset_name)
    if len(core) >= 3 and core.lower() in text.lower():
        return True
    # Also check first distinctive word of company name if >= 4 chars (e.g. "Nvidia" from "NVIDIA")
    tokens = [t for t in core.split() if len(t) >= 4]
    if tokens and re.search(rf"\b{re.escape(tokens[0])}\b", text, re.IGNORECASE):
        return True
    return False


@dataclass(frozen=True)
class FilteredCandidate:
    item: NewsItem
    eligible_symbols: list[str]
    company_names: dict[str, str]
    market_stats: dict[str, SymbolMarketStats]


@dataclass(frozen=True)
class SkippedNewsRecord:
    item: NewsItem
    skip_reason: str


def build_recent_traded_symbols(
    trades: Sequence[dict[str, Any]],
    current_ny_date: date,
    trading_dates: Sequence[date],
    cooldown_trading_days: int = 3,
) -> set[str]:
    """Return symbols currently open/planned or traded within the last 3 trading days."""
    recent: set[str] = set()
    for t in trades:
        if t.get("test") is True:
            continue
        status = str(t.get("status") or "").lower()
        sym = str(t.get("symbol") or "").strip().upper()
        if not sym:
            continue
        if status in {"open", "planned"}:
            recent.add(sym)
            continue
        if status == "closed":
            ref_ts = t.get("exit_time") or t.get("entry_time") or t.get("created_utc")
            if ref_ts:
                try:
                    t_date = to_ny_date(str(ref_ts))
                    if trading_days_elapsed(t_date, current_ny_date, trading_dates) <= cooldown_trading_days:
                        recent.add(sym)
                except Exception:
                    pass
    return recent


def filter_news_items(
    items: Sequence[NewsItem],
    seen_ids: set[str],
    seen_url_hashes: set[str],
    tradable_assets: dict[str, AssetInfo],
    open_position_symbols: set[str],
    recent_traded_symbols: set[str],
    rules: dict[str, Any],
    stats_lookup_fn: Any,
    now_utc: datetime | None = None,
    max_age_hours: float = 18.0,
) -> tuple[list[FilteredCandidate], list[SkippedNewsRecord]]:
    """Run all PRD §9 Step 7 deterministic filters before any Gemini API call."""
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref_now - timedelta(hours=max_age_hours)

    blocked_symbols = {str(s).strip().upper() for s in (rules.get("blocked_symbols") or [])}
    min_price = float(rules.get("min_price", 5.0))
    min_dvol = float(rules.get("min_dollar_volume", 20_000_000.0))

    # Pass 1: fast local checks + collect symbols needing 20-day market stats
    stage1: list[tuple[NewsItem, list[str]]] = []
    skipped: list[SkippedNewsRecord] = []
    symbols_needing_stats: set[str] = set()

    batch_seen_ids = set(seen_ids)
    batch_seen_hashes = set(seen_url_hashes)

    for item in items:
        if item.news_id in batch_seen_ids or item.url_hash in batch_seen_hashes:
            continue
        batch_seen_ids.add(item.news_id)
        batch_seen_hashes.add(item.url_hash)

        if not item.url.startswith(("http://", "https://")):
            skipped.append(SkippedNewsRecord(item=item, skip_reason="missing_or_invalid_url"))
            continue

        try:
            pub_dt = parse_utc_iso(item.published_utc)
        except ValueError:
            skipped.append(SkippedNewsRecord(item=item, skip_reason="invalid_timestamp"))
            continue

        if pub_dt < cutoff:
            skipped.append(SkippedNewsRecord(item=item, skip_reason="stale_over_18h"))
            continue

        if not item.symbols:
            skipped.append(SkippedNewsRecord(item=item, skip_reason="no_symbols"))
            continue

        if len(item.symbols) > 3:
            skipped.append(SkippedNewsRecord(item=item, skip_reason="roundup_more_than_3_symbols"))
            continue

        full_text = f"{item.headline} {item.text}"
        eligible: list[str] = []
        last_reason = "not_tradable_us_exchange"

        for sym in item.symbols:
            s = sym.upper()
            if s in blocked_symbols:
                last_reason = f"blocked_symbol:{s}"
                continue
            asset = tradable_assets.get(s)
            if asset is None or not asset.tradable or not asset.active:
                last_reason = f"not_tradable_nyse_nasdaq_amex:{s}"
                continue
            if asset.is_etf:
                last_reason = f"etf_or_fund_excluded:{s}"
                continue
            if s in open_position_symbols:
                last_reason = f"already_held:{s}"
                continue
            if s in recent_traded_symbols:
                last_reason = f"traded_within_3_days:{s}"
                continue
            if not text_mentions_company_or_ticker(full_text, s, asset.name):
                last_reason = f"company_not_named_in_text:{s}"
                continue
            eligible.append(s)
            symbols_needing_stats.add(s)

        if not eligible:
            skipped.append(SkippedNewsRecord(item=item, skip_reason=last_reason))
            continue

        stage1.append((item, eligible))

    # Pass 2: batch 20-day SIP price & dollar volume check
    stats_map: dict[str, SymbolMarketStats] = (
        stats_lookup_fn(sorted(symbols_needing_stats)) if symbols_needing_stats else {}
    )

    survivors: list[FilteredCandidate] = []
    for item, syms in stage1:
        passed_syms: list[str] = []
        item_stats: dict[str, SymbolMarketStats] = {}
        item_names: dict[str, str] = {}
        fail_reason = "missing_market_data"

        for s in syms:
            st = stats_map.get(s)
            if st is None:
                fail_reason = f"missing_market_bars:{s}"
                continue
            if st.last_close < min_price:
                fail_reason = f"price_below_min:{s}(${st.last_close:.2f}<${min_price:.2f})"
                continue
            if st.avg_dollar_volume_20d < min_dvol:
                fail_reason = (
                    f"low_liquidity:{s}(${st.avg_dollar_volume_20d / 1e6:.1f}M<${min_dvol / 1e6:.0f}M)"
                )
                continue
            passed_syms.append(s)
            item_stats[s] = st
            item_names[s] = tradable_assets[s].name

        if not passed_syms:
            skipped.append(SkippedNewsRecord(item=item, skip_reason=fail_reason))
            continue

        survivors.append(
            FilteredCandidate(
                item=item,
                eligible_symbols=passed_syms,
                company_names=item_names,
                market_stats=item_stats,
            )
        )

    return survivors, skipped
