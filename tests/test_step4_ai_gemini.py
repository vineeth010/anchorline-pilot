"""Step 4 unit tests: post-AI deterministic code checks, exact quote substring check, cost logging."""

from __future__ import annotations

from pathlib import Path

from anchorline.ai_gemini import (
    ScoredNewsPayload,
    record_gemini_usage,
    validate_scored_item,
    verify_quote_is_substring,
)
from anchorline.broker import SymbolMarketStats
from anchorline.filters import FilteredCandidate
from anchorline.news_alpaca import NewsItem, hash_url
from anchorline.settings import ALLOWED_ALPACA_BASE_URL, Settings
from anchorline.store import atomic_write_json, read_json


def _sample_candidate(
    headline: str = "Microsoft Announces $15B Multi-Year Cloud Defense Contract",
    text: str = "Microsoft Corporation today announced a $15 billion multi-year cloud contract expanding Azure deployments across federal agencies.",
    sym: str = "MSFT",
    company_name: str = "Microsoft Corporation",
) -> FilteredCandidate:
    url = "https://example.com/msft-contract"
    item = NewsItem(
        news_id="alpaca:9001",
        source="benzinga",
        url=url,
        url_hash=hash_url(url),
        headline=headline,
        published_utc="2026-12-17T14:30:00Z",
        symbols=[sym],
        text=text,
    )
    return FilteredCandidate(
        item=item,
        eligible_symbols=[sym],
        company_names={sym: company_name},
        market_stats={sym: SymbolMarketStats(sym, 440.0, 8_000_000_000.0, 20)},
    )


def test_quote_substring_check_accepts_exact_and_rejects_fabricated_or_long() -> None:
    cand = _sample_candidate()
    assert verify_quote_is_substring(
        "Microsoft Corporation today announced a $15 billion multi-year cloud contract",
        cand.item,
    )
    # Fabricated word ("$20 billion" instead of "$15 billion") must fail
    assert not verify_quote_is_substring(
        "Microsoft Corporation today announced a $20 billion multi-year cloud contract",
        cand.item,
    )
    # Over 25 words must fail
    long_quote = " ".join(["word"] * 26)
    assert not verify_quote_is_substring(long_quote, cand.item)


def test_validate_scored_item_enforces_all_section_9_rules() -> None:
    cand = _sample_candidate()
    base = dict(
        news_id="alpaca:9001",
        symbol="MSFT",
        sector="Technology",
        event_type="major_contract",
        direction="positive",
        materiality=0.85,
        confidence=0.80,
        is_specific_event=True,
        is_rumor_or_opinion=False,
        is_merger_target=False,
        is_biotech_trial_bet=False,
        is_crypto_linked=False,
        supporting_quote="Microsoft Corporation today announced a $15 billion multi-year cloud contract",
        reason="Microsoft won a $15B multi-year cloud defense contract. Major backlog expansion can drive institutional buying over the next two sessions. Broader tech weakness could mute upside.",
    )

    sig, err = validate_scored_item(ScoredNewsPayload(**base), cand)
    assert err is None and sig is not None
    assert sig.symbol == "MSFT"

    # Reject merger targets
    mt = ScoredNewsPayload(**{**base, "is_merger_target": True})
    assert validate_scored_item(mt, cand)[0] is None

    # Reject rumors/opinions
    rumor = ScoredNewsPayload(**{**base, "is_rumor_or_opinion": True})
    assert validate_scored_item(rumor, cand)[0] is None

    # Reject symbol not in candidate
    wrong_sym = ScoredNewsPayload(**{**base, "symbol": "NVDA"})
    assert validate_scored_item(wrong_sym, cand)[0] is None

    # Reject quote missing company name/ticker
    no_comp_cand = _sample_candidate(
        headline="Microsoft Announces $15B Multi-Year Cloud Defense Contract",
        text="Microsoft Corporation signed the deal. The agreement spans five fiscal years with fixed annual payments.",
    )
    no_comp_quote = ScoredNewsPayload(
        **{
            **base,
            "supporting_quote": "The agreement spans five fiscal years with fixed annual payments.",
        }
    )
    assert validate_scored_item(no_comp_quote, no_comp_cand)[0] is None


def test_record_gemini_usage_tracks_free_tier_and_list_price_equivalent(tmp_path: Path) -> None:
    real_cfg = Path(__file__).resolve().parents[1] / "config"
    (tmp_path / "config").mkdir()
    for f in real_cfg.glob("*.json"):
        atomic_write_json(tmp_path / "config" / f.name, read_json(f))

    s = Settings(
        repo_root=tmp_path,
        alpaca_api_key_id="k",
        alpaca_api_secret_key="s",
        alpaca_base_url=ALLOWED_ALPACA_BASE_URL,
        gmail_address="a@b.com",
        gmail_app_password="p",
        gemini_api_key="g",
        report_to="r@b.com",
        rules_from="r@b.com",
        sec_user_agent="ua",
    )
    row = record_gemini_usage(
        s,
        model_name="gemini-3.8-flash",
        input_tokens=100_000,
        output_tokens=20_000,
        date_str="2026-12-17",
    )
    assert row["model"] == "gemini-3.8-flash"
    assert row["gemini_cost_usd"] == 0.0  # Free tier actual $0
    # 0.1M * $0.75 + 0.02M * $3.75 = $0.075 + $0.075 = $0.15
    assert abs(row["list_price_equiv_usd"] - 0.15) < 1e-6
