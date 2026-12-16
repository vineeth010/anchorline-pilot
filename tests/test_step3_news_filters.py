"""Step 3 unit tests: HTML cleaning, quote preservation, and Step 7 pre-AI news filters."""

from __future__ import annotations

from datetime import datetime, timezone

from anchorline.broker import AssetInfo, SymbolMarketStats
from anchorline.filters import filter_news_items, text_mentions_company_or_ticker
from anchorline.news_alpaca import NewsItem, clean_html_text, hash_url


def test_clean_html_strips_tags_and_unescapes_entities() -> None:
    raw = (
        '<p>Corsair Gaming, Inc. (NASDAQ:<a href="https://example.com">CRSR</a>) '
        "(&ldquo;Corsair&rdquo;) announced a $500M buyback &amp; raised Q4 guidance.</p>"
    )
    cleaned = clean_html_text(raw)
    assert "<p>" not in cleaned
    assert "<a" not in cleaned
    assert '("Corsair") announced a $500M buyback & raised Q4 guidance.' in cleaned


def test_text_mentions_company_or_ticker() -> None:
    assert text_mentions_company_or_ticker("Apple unveils new enterprise server chip", "AAPL", "Apple Inc. Common Stock")
    assert text_mentions_company_or_ticker("Strong cloud bookings lift MSFT shares", "MSFT", "Microsoft Corporation")
    assert not text_mentions_company_or_ticker("Broad stock market rally continues", "AAPL", "Apple Inc. Common Stock")


def test_step7_filters_reject_roundups_etfs_penny_low_vol_and_keep_valid() -> None:
    now = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
    assets = {
        "AAPL": AssetInfo("AAPL", "Apple Inc. Common Stock", "NASDAQ", True, True, True, False),
        "PENNY": AssetInfo("PENNY", "Penny Co. Common Stock", "NASDAQ", True, True, True, False),
        "ILLIQ": AssetInfo("ILLIQ", "Illiquid Corp Common Stock", "NYSE", True, True, True, False),
        "QQQ": AssetInfo("QQQ", "Invesco QQQ Trust", "NASDAQ", True, True, True, True),
    }

    def fake_stats(syms: list[str]) -> dict[str, SymbolMarketStats]:
        table = {
            "AAPL": SymbolMarketStats("AAPL", 240.0, 5_000_000_000.0, 20),
            "PENNY": SymbolMarketStats("PENNY", 3.50, 30_000_000.0, 20),
            "ILLIQ": SymbolMarketStats("ILLIQ", 25.0, 4_000_000.0, 20),
        }
        return {s: table[s] for s in syms if s in table}

    def mk_item(nid: str, syms: list[str], headline: str, pub: str = "2026-12-17T14:00:00Z") -> NewsItem:
        url = f"https://example.com/{nid}"
        return NewsItem(nid, "benzinga", url, hash_url(url), headline, pub, syms, headline)

    items = [
        mk_item("alpaca:1", ["AAPL", "MSFT", "GOOG", "NVDA"], "Tech stocks move higher today"),  # >3 syms
        mk_item("alpaca:2", ["QQQ"], "Invesco QQQ inflows surge"),  # ETF
        mk_item("alpaca:3", ["PENNY"], "Penny announces new contract"),  # < $5
        mk_item("alpaca:4", ["ILLIQ"], "Illiquid Corp wins regional award"),  # < $20M dvol
        mk_item("alpaca:5", ["AAPL"], "Apple wins $4B enterprise contract", pub="2026-12-16T10:00:00Z"),  # >18h stale
        mk_item("alpaca:6", ["AAPL"], "Apple announces $110B share buyback authorization"),  # VALID
    ]

    rules = {"min_price": 5.0, "min_dollar_volume": 20_000_000, "blocked_symbols": ["COIN"]}
    survivors, skipped = filter_news_items(
        items=items,
        seen_ids=set(),
        seen_url_hashes=set(),
        tradable_assets=assets,
        open_position_symbols=set(),
        recent_traded_symbols=set(),
        rules=rules,
        stats_lookup_fn=fake_stats,
        now_utc=now,
    )

    assert len(survivors) == 1
    assert survivors[0].item.news_id == "alpaca:6"
    assert survivors[0].eligible_symbols == ["AAPL"]

    reasons = {r.item.news_id: r.skip_reason for r in skipped}
    assert reasons["alpaca:1"] == "roundup_more_than_3_symbols"
    assert "etf" in reasons["alpaca:2"] or "blocked" in reasons["alpaca:2"]
    assert "price_below_min" in reasons["alpaca:3"]
    assert "low_liquidity" in reasons["alpaca:4"]
    assert reasons["alpaca:5"] == "stale_over_18h"
