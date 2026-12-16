"""Step 1 unit tests: paper-trading URL guard, secret redaction, atomic store, config seeds."""

from __future__ import annotations

from pathlib import Path

import pytest

from anchorline.settings import (
    ALLOWED_ALPACA_BASE_URL,
    PaperTradingGuardError,
    Settings,
    get_active_rules,
    load_costs_config,
    load_pilot_config,
    verify_paper_only,
)
from anchorline.store import atomic_write_json, ensure_data_files, read_json


def test_paper_url_guard_accepts_exact_paper_url() -> None:
    assert verify_paper_only("https://paper-api.alpaca.markets") == ALLOWED_ALPACA_BASE_URL
    assert verify_paper_only("https://paper-api.alpaca.markets/") == ALLOWED_ALPACA_BASE_URL


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        None,
        "https://api.alpaca.markets",
        "https://api.alpaca.markets/v2",
        "https://paper-api.alpaca.markets/v2",
        "http://paper-api.alpaca.markets",
        "https://evil.example.com",
    ],
)
def test_paper_url_guard_rejects_non_paper_or_v2_urls(bad_url: str | None) -> None:
    with pytest.raises(PaperTradingGuardError):
        verify_paper_only(bad_url)


def test_secret_redaction_scrubs_all_secret_fields(tmp_path: Path) -> None:
    s = Settings(
        repo_root=tmp_path,
        alpaca_api_key_id="PK_FAKE_KEY_12345",
        alpaca_api_secret_key="SK_FAKE_SECRET_67890",
        alpaca_base_url=ALLOWED_ALPACA_BASE_URL,
        gmail_address="test@example.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gemini_api_key="AQ.FAKE_GEMINI_TOKEN_XYZ",
        report_to="dest@example.com",
        rules_from="dest@example.com",
        sec_user_agent="TestAgent test@example.com",
    )
    msg = (
        "Error calling API with PK_FAKE_KEY_12345 and SK_FAKE_SECRET_67890 "
        "pwd1=abcd efgh ijkl mnop pwd2=abcdefghijklmnop gem=AQ.FAKE_GEMINI_TOKEN_XYZ"
    )
    redacted = s.redact(msg)
    assert "PK_FAKE_KEY_12345" not in redacted
    assert "SK_FAKE_SECRET_67890" not in redacted
    assert "abcd efgh ijkl mnop" not in redacted
    assert "abcdefghijklmnop" not in redacted
    assert "AQ.FAKE_GEMINI_TOKEN_XYZ" not in redacted
    assert "[REDACTED]" in redacted


def test_configs_and_seed_bootstrap(tmp_path: Path) -> None:
    pilot = load_pilot_config()
    assert pilot == {"start": "2026-12-17", "end": "2026-12-23"}

    version, rules, _ = get_active_rules()
    assert version == 1
    assert rules["long_only"] is True
    assert rules["entry_cap_pct"] == 8.0
    assert rules["abs_cap_pct"] == 10.0
    assert rules["cash_floor_pct"] == 15.0
    assert rules["trade_target"] == 20

    costs_cfg = load_costs_config()
    assert costs_cfg["models"] == [
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-2.5-flash-lite",
    ]

    # Bootstrap data dir in isolated tmp_path using real config seeds
    real_cfg = Path(__file__).resolve().parents[1] / "config"
    tmp_cfg = tmp_path / "config"
    tmp_cfg.mkdir()
    for f in real_cfg.glob("*.json"):
        atomic_write_json(tmp_cfg / f.name, read_json(f))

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
    ensure_data_files(s)
    families = read_json(tmp_path / "data" / "families.json")
    assert len(families) == 14
    assert sum(f["contribution_usd"] for f in families) == 100000
    assert sum(f["units"] for f in families) == 10000
