"""NAV snapshot tracking and 14-family unit valuation (PRD §7, §15)."""

from __future__ import annotations

from typing import Any

from anchorline.broker import AlpacaBroker
from anchorline.settings import Settings
from anchorline.store import atomic_write_json, ensure_data_files, make_record_id, read_json, utc_now_iso

TOTAL_PILOT_UNITS = 10_000.0


def record_nav_snapshot(
    settings: Settings,
    broker: AlpacaBroker,
) -> dict[str, Any]:
    """Capture live account equity, cash, positions, unit NAV, and SPY baseline into data/nav.json."""
    ensure_data_files(settings)
    account = broker.get_account_snapshot()
    positions = broker.get_positions()
    spy_price = broker.get_spy_price()

    meta_path = settings.data_dir / "meta.json"
    meta: dict[str, Any] = read_json(meta_path, default={})
    starting_equity = float(meta.get("starting_equity") or 100000.0)

    if spy_price and not meta.get("starting_spy_close"):
        meta["starting_spy_close"] = spy_price

    starting_spy = float(meta.get("starting_spy_close") or spy_price or 0.0)
    now_iso = utc_now_iso()

    positions_val = round(sum(p.market_value for p in positions), 2)
    nav_per_unit = round(account.equity / TOTAL_PILOT_UNITS, 4)
    cash_pct = round((account.cash / account.equity) * 100.0, 2) if account.equity > 0 else 0.0
    port_ret_pct = (
        round(((account.equity - starting_equity) / starting_equity) * 100.0, 3)
        if starting_equity > 0
        else 0.0
    )
    today_ret_pct = (
        round(((account.equity - account.last_equity) / account.last_equity) * 100.0, 3)
        if account.last_equity > 0
        else 0.0
    )
    spy_ret_pct = (
        round(((spy_price - starting_spy) / starting_spy) * 100.0, 3)
        if (spy_price and starting_spy > 0)
        else 0.0
    )

    live_positions_payload = [
        {
            "symbol": p.symbol,
            "qty": p.qty,
            "avg_entry_price": p.avg_entry_price,
            "current_price": p.current_price,
            "market_value": p.market_value,
            "pct_of_equity": round((p.market_value / account.equity) * 100.0, 3)
            if account.equity > 0
            else 0.0,
            "unrealized_pl": p.unrealized_pl,
            "unrealized_plpc": p.unrealized_plpc,
        }
        for p in positions
    ]
    meta["live_positions"] = live_positions_payload
    meta["last_nav_utc"] = now_iso
    atomic_write_json(meta_path, meta)

    snap = {
        "id": make_record_id("NAV"),
        "created_utc": now_iso,
        "timestamp_utc": now_iso,
        "equity": account.equity,
        "last_equity": account.last_equity,
        "cash": account.cash,
        "cash_pct": cash_pct,
        "positions_value": positions_val,
        "open_positions_count": len(positions),
        "nav_per_unit": nav_per_unit,
        "portfolio_return_pct": port_ret_pct,
        "today_return_pct": today_ret_pct,
        "portfolio_index_100": round(100.0 * (1.0 + port_ret_pct / 100.0), 3),
        "spy_close": spy_price,
        "spy_return_pct": spy_ret_pct,
        "spy_index_100": round(100.0 * (1.0 + spy_ret_pct / 100.0), 3),
    }

    nav_path = settings.data_dir / "nav.json"
    nav_rows: list[dict[str, Any]] = read_json(nav_path, default=[])
    nav_rows.append(snap)
    if len(nav_rows) > 1000:
        nav_rows = nav_rows[-1000:]
    atomic_write_json(nav_path, nav_rows)
    return snap


def compute_family_valuation(
    family: dict[str, Any],
    nav_per_unit: float,
    live_positions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute mutual-fund style unit valuation for a client family (PRD §15)."""
    units = float(family["units"])
    contribution = float(family["contribution_usd"])
    share_fraction = units / TOTAL_PILOT_UNITS
    current_value = round(units * nav_per_unit, 2)
    gain_usd = round(current_value - contribution, 2)
    gain_pct = round((gain_usd / contribution) * 100.0, 3) if contribution > 0 else 0.0

    position_shares = [
        {
            "symbol": p["symbol"],
            "family_value_usd": round(float(p["market_value"]) * share_fraction, 2),
        }
        for p in live_positions
    ]
    return {
        "code": family["code"],
        "contribution_usd": contribution,
        "units": int(units),
        "share_pct": round(share_fraction * 100.0, 2),
        "nav_per_unit": nav_per_unit,
        "current_value_usd": current_value,
        "gain_loss_usd": gain_usd,
        "gain_loss_pct": gain_pct,
        "open_position_shares": position_shares,
    }
