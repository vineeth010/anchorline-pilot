"""Step 2 unit tests: trading-day counting, NY date conversion, ETF/fund name detection."""

from __future__ import annotations

from datetime import date

from anchorline.broker import (
    is_etf_or_fund_name,
    nth_trading_day_after,
    to_ny_date,
    trading_days_elapsed,
)


PILOT_CALENDAR = [
    date(2026, 12, 17),  # Thu
    date(2026, 12, 18),  # Fri
    date(2026, 12, 21),  # Mon
    date(2026, 12, 22),  # Tue
    date(2026, 12, 23),  # Wed
]


def test_trading_days_elapsed_across_weekend() -> None:
    entry = date(2026, 12, 17)
    assert trading_days_elapsed(entry, date(2026, 12, 17), PILOT_CALENDAR) == 0
    assert trading_days_elapsed(entry, date(2026, 12, 18), PILOT_CALENDAR) == 1
    assert trading_days_elapsed(entry, date(2026, 12, 19), PILOT_CALENDAR) == 1  # Saturday
    assert trading_days_elapsed(entry, date(2026, 12, 21), PILOT_CALENDAR) == 2  # Monday = Day +2
    assert trading_days_elapsed(entry, date(2026, 12, 22), PILOT_CALENDAR) == 3


def test_nth_trading_day_after() -> None:
    assert nth_trading_day_after(date(2026, 12, 17), 2, PILOT_CALENDAR) == date(2026, 12, 21)
    assert nth_trading_day_after(date(2026, 12, 18), 2, PILOT_CALENDAR) == date(2026, 12, 22)
    assert nth_trading_day_after(date(2026, 12, 21), 2, PILOT_CALENDAR) == date(2026, 12, 23)


def test_to_ny_date_handles_late_utc_timestamps() -> None:
    # 20:30 UTC is 15:30 ET on the same day, even though it is 02:00 IST next day
    assert to_ny_date("2026-12-17T20:30:00Z") == date(2026, 12, 17)
    # 01:00 UTC is 20:00 ET the previous evening
    assert to_ny_date("2026-12-18T01:00:00Z") == date(2026, 12, 17)


def test_etf_and_fund_detection() -> None:
    assert is_etf_or_fund_name("SPDR S&P 500 ETF Trust") is True
    assert is_etf_or_fund_name("ProShares UltraPro QQQ") is True
    assert is_etf_or_fund_name("Direxion Daily Semiconductor Bull 3X Shares") is True
    assert is_etf_or_fund_name("iShares Bitcoin Trust") is True
    assert is_etf_or_fund_name("Apple Inc.") is False
    assert is_etf_or_fund_name("Microsoft Corporation") is False
    assert is_etf_or_fund_name("Eli Lilly and Company") is False
