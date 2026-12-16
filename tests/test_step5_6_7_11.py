"""Unit tests for Steps 5, 6, 7, 11: rules engine sizing/pacing/stops/windows, learning, and family NAV."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from anchorline.broker import AccountSnapshot
from anchorline.learning import apply_learning_from_closed_trades, compute_updated_trust
from anchorline.nav import compute_family_valuation
from anchorline.rules_engine import (
    check_loss_stops,
    compute_pacing_threshold,
    compute_position_size,
    is_within_entry_window_utc,
    next_trade_id,
)
from anchorline.settings import ALLOWED_ALPACA_BASE_URL, Settings, get_active_rules
from anchorline.store import atomic_write_json, ensure_data_files, read_json

PILOT_DATES = [
    date(2026, 12, 17),
    date(2026, 12, 18),
    date(2026, 12, 21),
    date(2026, 12, 22),
    date(2026, 12, 23),
]


def test_position_sizing_math_and_caps() -> None:
    _, rules, _ = get_active_rules()
    # At threshold (0.35), pct = size_min_pct (4%) -> $4,000 -> floor(4000 / 100) = 40 shares
    pct, qty, val = compute_position_size(
        equity=100_000.0, latest_ask=100.0, signal_score=0.35, threshold=0.35, rules=rules
    )
    assert pct == 4.0
    assert qty == 40
    assert val == 4000.0

    # At score >= 1.0, pct = size_max_pct (7%) -> $7,000 -> floor(7000 / 250) = 28 shares
    pct2, qty2, val2 = compute_position_size(
        equity=100_000.0, latest_ask=250.0, signal_score=1.10, threshold=0.35, rules=rules
    )
    assert pct2 == 7.0
    assert qty2 == 28
    assert val2 == 7000.0

    # Expensive stock ($5,000/share > $4,000 allocation) -> 0 shares (rejected)
    _, qty3, _ = compute_position_size(
        equity=100_000.0, latest_ask=5000.0, signal_score=0.35, threshold=0.35, rules=rules
    )
    assert qty3 == 0


def test_pacing_threshold_lowers_by_15_pct_but_never_below_floor() -> None:
    _, rules, _ = get_active_rules()
    # Day 3 (Mon Dec 21): 2 prior days elapsed -> expected = 20 * (2/5) = 8.0 trades
    # With only 2 trades so far (behind by 6 >= 3), threshold = 0.35 * 0.85 = 0.2975
    trades = [{"status": "closed"}, {"status": "open"}]
    eff, expected, count = compute_pacing_threshold(
        rules, trades, date(2026, 12, 21), PILOT_DATES
    )
    assert expected == 8.0
    assert count == 2
    assert eff == 0.2975

    # Floor test: if base threshold were 0.30, 0.30 * 0.85 = 0.255 -> clamped to floor 0.28
    low_rules = {**rules, "entry_threshold": 0.30}
    eff_floor, _, _ = compute_pacing_threshold(
        low_rules, trades, date(2026, 12, 21), PILOT_DATES
    )
    assert eff_floor == 0.28


def test_entry_utc_windows_normal_and_last_day() -> None:
    # 14:35 UTC (first 5 min after open) -> blocked (must wait until 14:45 UTC)
    ok, _ = is_within_entry_window_utc(datetime(2026, 12, 17, 14, 35, tzinfo=timezone.utc), False)
    assert not ok

    # 18:00 UTC on normal day -> allowed; on pilot's last day -> blocked (>17:00 UTC)
    ok_norm, _ = is_within_entry_window_utc(datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc), False)
    ok_last, _ = is_within_entry_window_utc(datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc), True)
    assert ok_norm is True
    assert ok_last is False


def test_daily_and_pilot_loss_stops() -> None:
    _, rules, _ = get_active_rules()
    # Healthy account
    ok_acct = AccountSnapshot(99_000.0, 50_000.0, 50_000.0, 99_500.0, "1", False)
    assert check_loss_stops(ok_acct, 100_000.0, rules) is None

    # Daily loss >= 2% vs last_equity
    daily_hit = AccountSnapshot(97_800.0, 50_000.0, 50_000.0, 100_000.0, "1", False)
    reason = check_loss_stops(daily_hit, 100_000.0, rules)
    assert reason is not None and "daily_loss_stop" in reason

    # Pilot loss >= 5% vs starting_equity
    pilot_hit = AccountSnapshot(94_900.0, 50_000.0, 50_000.0, 95_000.0, "1", False)
    reason2 = check_loss_stops(pilot_hit, 100_000.0, rules)
    assert reason2 is not None and "pilot_loss_stop" in reason2


def test_trade_id_sequence() -> None:
    existing = [{"id": "T20261217-001"}, {"id": "T20261217-002"}]
    assert next_trade_id(existing, date(2026, 12, 17)) == "T20261217-003"
    assert next_trade_id(existing, date(2026, 12, 18)) == "T20261218-001"


def test_source_trust_learning_formula_and_idempotency(tmp_path: Path) -> None:
    # +4% win -> +0.10 step
    assert compute_updated_trust(0.90, 4.0) == 1.0
    # -2% loss -> -0.05 step
    assert compute_updated_trust(0.90, -2.0) == 0.85
    # Clamping at [0.3, 1.5]
    assert compute_updated_trust(1.48, 8.0) == 1.5
    assert compute_updated_trust(0.32, -6.0) == 0.3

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
    ensure_data_files(s)
    atomic_write_json(
        s.data_dir / "trades.json",
        [
            {
                "id": "T20261217-001",
                "symbol": "MSFT",
                "source": "benzinga",
                "status": "closed",
                "pnl_pct": 4.0,
                "exit_time": "2026-12-18T19:30:00Z",
                "test": False,
            },
            {
                "id": "T20261216-TEST",
                "symbol": "AAPL",
                "source": "benzinga",
                "status": "closed",
                "pnl_pct": -10.0,
                "exit_time": "2026-12-16T18:00:00Z",
                "test": True,  # Must be excluded from learning!
            },
        ],
    )

    updates1 = apply_learning_from_closed_trades(s)
    assert len(updates1) == 1
    assert updates1[0]["new"] == 1.0
    # Second run is idempotent
    assert apply_learning_from_closed_trades(s) == []


def test_family_f01_unit_valuation() -> None:
    f01 = {"code": "F01", "contribution_usd": 14000, "units": 1400}
    positions = [{"symbol": "MSFT", "market_value": 5000.0}]
    val = compute_family_valuation(f01, nav_per_unit=10.50, live_positions=positions)
    assert val["share_pct"] == 14.0
    assert val["current_value_usd"] == 14700.0
    assert val["gain_loss_usd"] == 700.0
    assert val["gain_loss_pct"] == 5.0
    assert val["open_position_shares"] == [{"symbol": "MSFT", "family_value_usd": 700.0}]
