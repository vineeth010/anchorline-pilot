"""One-time / idempotent Alpaca paper account setup (PRD §5).

Turns off margin (max_margin_multiplier="1") and shorting (no_shorting=True),
verifies paper account state, and records starting equity baseline in data/meta.json.
"""

from __future__ import annotations

import json
from typing import Any

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import QueryOrderStatus
from alpaca.trading.requests import GetOrdersRequest

from anchorline.settings import Settings, load_settings, verify_paper_only
from anchorline.store import atomic_write_json, ensure_data_files, read_json, utc_now_iso


def run_setup_account(settings: Settings | None = None) -> dict[str, Any]:
    cfg_settings = settings or load_settings(require_alpaca=True)
    verified_url = verify_paper_only(cfg_settings.alpaca_base_url)
    ensure_data_files(cfg_settings)

    client = TradingClient(
        api_key=cfg_settings.alpaca_api_key_id,
        secret_key=cfg_settings.alpaca_api_secret_key,
        paper=True,
        url_override=verified_url,
    )

    current_cfg = client.get_account_configurations()
    current_cfg.max_margin_multiplier = "1"
    current_cfg.no_shorting = True
    updated_cfg = client.set_account_configurations(current_cfg)

    account = client.get_account()
    positions = client.get_all_positions()
    open_orders = client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))

    equity = round(float(account.equity), 2)
    cash = round(float(account.cash), 2)
    buying_power = round(float(account.buying_power), 2)
    is_fresh_100k = (
        abs(equity - 100000.0) <= 50.0
        and len(positions) == 0
        and len(open_orders) == 0
    )

    meta_path = cfg_settings.data_dir / "meta.json"
    meta = read_json(meta_path, default={})
    now = utc_now_iso()

    if not meta.get("starting_equity_locked"):
        meta["starting_equity"] = 100000.0 if is_fresh_100k else equity
        meta["starting_equity_locked"] = True

    meta["account_configured"] = True
    meta["last_setup_utc"] = now
    meta["account_config_snapshot"] = {
        "max_margin_multiplier": str(updated_cfg.max_margin_multiplier),
        "no_shorting": bool(updated_cfg.no_shorting),
        "fractional_trading": bool(updated_cfg.fractional_trading),
        "suspend_trade": bool(updated_cfg.suspend_trade),
    }
    atomic_write_json(meta_path, meta)

    result = {
        "alpaca_base_url": verified_url,
        "account_status": str(account.status),
        "max_margin_multiplier": str(updated_cfg.max_margin_multiplier),
        "no_shorting": bool(updated_cfg.no_shorting),
        "account_multiplier": str(account.multiplier),
        "shorting_enabled": bool(account.shorting_enabled),
        "equity": equity,
        "cash": cash,
        "buying_power": buying_power,
        "open_positions": len(positions),
        "open_orders": len(open_orders),
        "is_fresh_100k": is_fresh_100k,
        "baseline_starting_equity": meta["starting_equity"],
    }
    return result


def main() -> None:
    summary = run_setup_account()
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
