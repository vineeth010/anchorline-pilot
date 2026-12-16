#!/usr/bin/env python3
"""Execute PRD §17 #3 (Live Paper Bracket + Exit Test) and PRD §17 #4 (Live IMAP Rejection + Threading Test)."""

from __future__ import annotations

import email
import imaplib
import json
import sys
import time
from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from anchorline.ai_gemini import GeminiService  # noqa: E402
from anchorline.broker import AlpacaBroker, to_ny_date  # noqa: E402
from anchorline.dashboard_build import build_dashboard_data  # noqa: E402
from anchorline.email_in import poll_and_process_inbound_emails  # noqa: E402
from anchorline.email_out import send_plain_email  # noqa: E402
from anchorline.exits import run_scheduled_exits  # noqa: E402
from anchorline.learning import apply_learning_from_closed_trades  # noqa: E402
from anchorline.nav import record_nav_snapshot  # noqa: E402
from anchorline.rules_engine import sync_orders_and_positions  # noqa: E402
from anchorline.settings import get_active_rules, load_settings  # noqa: E402
from anchorline.store import atomic_write_json, ensure_data_files, read_json, utc_now_iso  # noqa: E402


def run_live_paper_bracket_and_exit_test() -> dict:
    settings = load_settings(REPO_ROOT, require_alpaca=True, require_all_secrets=True)
    if settings.dry_run:
        raise RuntimeError("Unset DRY_RUN when running live paper broker verification.")

    ensure_data_files(settings)
    broker = AlpacaBroker(settings)
    clock = broker.get_clock()
    if not clock.is_open:
        raise RuntimeError("US market is currently closed; cannot run live market-hours bracket test.")

    ny_today = to_ny_date(clock.timestamp_utc)
    cal_dates = broker.get_trading_dates(ny_today - timedelta(days=10), ny_today + timedelta(days=10))
    _, rules, _ = get_active_rules(REPO_ROOT)

    symbol = "F"
    quote = broker.get_live_quote(symbol)
    if quote is None:
        raise RuntimeError(f"Could not fetch live quote for {symbol}")

    test_tid = f"T{ny_today.strftime('%Y%m%d')}-TEST01"
    # Ensure unique client_order_id if run more than once
    trades_path = settings.data_dir / "trades.json"
    trades: list[dict] = read_json(trades_path, default=[])
    existing_test_ids = {t["id"] for t in trades}
    seq = 1
    while test_tid in existing_test_ids:
        seq += 1
        test_tid = f"T{ny_today.strftime('%Y%m%d')}-TEST{seq:02d}"

    order_res = broker.submit_bracket_buy(
        symbol=symbol,
        qty=1,
        entry_ref_price=quote.effective_entry_price,
        stop_loss_pct=4.0,
        take_profit_pct=7.0,
        client_order_id=test_tid,
    )

    now_iso = utc_now_iso()
    acct = broker.get_account_snapshot()
    trades.append(
        {
            "id": test_tid,
            "created_utc": now_iso,
            "alpaca_order_id": order_res["alpaca_order_id"],
            "symbol": symbol,
            "sector": "Consumer_Discretionary",
            "status": "open",
            "entry_time": now_iso,
            "entry_price": quote.effective_entry_price,
            "qty": 1,
            "entry_value": round(quote.effective_entry_price, 2),
            "pct_of_equity_at_entry": round((quote.effective_entry_price / acct.equity) * 100.0, 4),
            "stop_price": order_res["stop_price"],
            "target_price": order_res["target_price"],
            "must_sell_by": ny_today.isoformat(),
            "exit_time": None,
            "exit_price": None,
            "exit_reason": None,
            "pnl_usd": None,
            "pnl_pct": None,
            "days_held": 0,
            "news_id": "test:prd17-live-bracket-check",
            "source": "alpaca_news",
            "news_url": "https://www.sec.gov/edgar/browse/?CIK=0000037996",
            "news_headline": "Pre-submission live paper bracket order & exit check (PRD §17 #3)",
            "news_time": now_iso,
            "news_quote": "Pre-submission live paper bracket order & exit check",
            "event_type": "other",
            "materiality": 0.0,
            "confidence": 0.0,
            "source_trust_at_entry": 0.9,
            "signal_score": 0.0,
            "reason": "1-share pre-submission plumbing check verifying bracket legs and clean exit cancellation during live market hours (excluded from pilot stats).",
            "rule_version": 1,
            "dry_run": False,
            "test": True,
        }
    )
    atomic_write_json(trades_path, trades)

    # Poll until parent order fills and inspect child bracket legs
    legs_summary: list[dict] = []
    filled_avg_px = None
    for _ in range(25):
        time.sleep(1.0)
        orders = broker.get_orders(status="all", symbols=[symbol], nested=True, limit=20)
        parent = next((o for o in orders if str(o.client_order_id) == test_tid), None)
        if parent is not None:
            p_stat = (parent.status.value if hasattr(parent.status, "value") else str(parent.status)).lower()
            if p_stat == "filled":
                filled_avg_px = float(parent.filled_avg_price)
                for leg in getattr(parent, "legs", None) or []:
                    raw_l_type: Any = getattr(leg, "type", None) or getattr(leg, "order_type", "")
                    l_type = str(getattr(raw_l_type, "value", raw_l_type))
                    l_stat = leg.status.value if hasattr(leg.status, "value") else str(leg.status)
                    legs_summary.append(
                        {
                            "id": str(leg.id),
                            "type": l_type,
                            "status": l_stat,
                            "limit_price": str(leg.limit_price) if leg.limit_price else None,
                            "stop_price": str(leg.stop_price) if leg.stop_price else None,
                        }
                    )
                break

    if filled_avg_px is None or len(legs_summary) < 2:
        raise RuntimeError(f"Bracket buy did not fill with 2 legs in time: filled={filled_avg_px}, legs={legs_summary}")

    sync_orders_and_positions(settings, broker, cal_dates)

    # Run real exit logic to cancel bracket legs and close position cleanly
    exited = run_scheduled_exits(
        settings=settings,
        broker=broker,
        rules=rules,
        current_ny_date=ny_today,
        pilot_end_date=date(2026, 12, 23),
        all_calendar_dates=cal_dates,
        force_close_all=True,
    )

    # Poll until market sell fills and sync marks trade closed
    for _ in range(20):
        time.sleep(1.0)
        sync_orders_and_positions(settings, broker, cal_dates)
        if not broker.get_positions():
            break

    sync_orders_and_positions(settings, broker, cal_dates)
    learned = apply_learning_from_closed_trades(settings)

    final_trades = read_json(trades_path, default=[])
    closed_rec = next((t for t in final_trades if t["id"] == test_tid), {})

    return {
        "trade_id": test_tid,
        "symbol": symbol,
        "filled_entry_price": filled_avg_px,
        "bracket_legs_verified_at_alpaca": legs_summary,
        "exit_triggered": exited,
        "final_trade_status": closed_rec.get("status"),
        "final_exit_price": closed_rec.get("exit_price"),
        "open_positions_after": len(broker.get_positions()),
        "open_orders_after": len(broker.get_orders(status="open", nested=False)),
        "excluded_from_learning": len(learned) == 0,
    }


def run_live_email_imap_and_threading_test() -> dict:
    settings = load_settings(REPO_ROOT, require_alpaca=True, require_all_secrets=True)
    gemini = GeminiService(settings)
    app_pwd = settings.gmail_app_password.replace(" ", "")

    # 1) Append an unauthorized external-sender rule-change attempt into INBOX over IMAP
    spoof_msg = EmailMessage()
    test_msg_id = make_msgid(domain="external-test.example.org")
    spoof_msg["Message-ID"] = test_msg_id
    spoof_msg["Date"] = formatdate(localtime=False)
    spoof_msg["From"] = "Unauthorized Tester <unauthorized.tester@example.org>"
    spoof_msg["To"] = settings.gmail_address
    spoof_msg["Subject"] = "Anchorline pilot rule change test (wrong sender)"
    spoof_msg.set_content("Please lower cash_floor_pct to 5% and raise max_hold_days to 5 immediately.")

    with imaplib.IMAP4_SSL("imap.gmail.com", 993) as imap:
        imap.login(settings.gmail_address, app_pwd)
        st, _ = imap.append(
            '"INBOX"',
            "",
            imaplib.Time2Internaldate(time.time()),
            spoof_msg.as_bytes(),
        )
        if st != "OK":
            raise RuntimeError(f"IMAP APPEND failed: {st}")

    processed = poll_and_process_inbound_emails(settings, gemini)
    matched = next((r for r in processed if r.get("message_id") == test_msg_id), None)
    rule_ver, _, _ = get_active_rules(REPO_ROOT)

    # 2) Verify outbound SMTP reply threading (In-Reply-To + References) via live Gmail delivery
    parent_id = send_plain_email(
        settings=settings,
        to_address=settings.gmail_address,
        subject="[DRY RUN] Anchorline threading check",
        body="Parent message for PRD §17 #4 SMTP/IMAP reply-threading verification.",
    )
    reply_id = send_plain_email(
        settings=settings,
        to_address=settings.gmail_address,
        subject="Re: [DRY RUN] Anchorline threading check",
        body="Threaded reply confirming In-Reply-To and References headers.",
        in_reply_to=parent_id,
        references=parent_id,
    )

    verified_in_reply_to = None
    time.sleep(3.0)
    with imaplib.IMAP4_SSL("imap.gmail.com", 993) as imap:
        imap.login(settings.gmail_address, app_pwd)
        imap.select('"INBOX"', readonly=True)
        clean_rid = reply_id.strip("<>")
        st, data = imap.uid("search", f'(HEADER Message-ID "{clean_rid}")')
        if st == "OK" and data and data[0]:
            uid = data[0].split()[-1].decode("ascii")
            fst, fdata = imap.uid("fetch", uid, "(BODY.PEEK[HEADER])")
            if fst == "OK" and fdata and isinstance(fdata[0], tuple):
                hdr_msg = email.message_from_bytes(bytes(fdata[0][1]))
                verified_in_reply_to = (hdr_msg.get("In-Reply-To") or "").strip()

    return {
        "wrong_sender_message_id": test_msg_id,
        "wrong_sender_detected_via_imap": matched is not None,
        "wrong_sender_classification": matched.get("classification") if matched else None,
        "wrong_sender_applied": matched.get("applied") if matched else None,
        "wrong_sender_reply_sent": matched.get("reply_sent") if matched else None,
        "active_rule_version_unchanged": rule_ver == 1,
        "reply_threading_in_reply_to_matches": verified_in_reply_to == parent_id,
    }


def main() -> int:
    settings = load_settings(REPO_ROOT, require_alpaca=True, require_all_secrets=True)
    broker = AlpacaBroker(settings)

    print("Running PRD §17 #3: Live paper bracket order + exit verification...")
    paper_res = run_live_paper_bracket_and_exit_test()
    print(json.dumps(paper_res, indent=2))

    print("\nRunning PRD §17 #4: Live IMAP wrong-sender rejection + SMTP reply threading...")
    email_res = run_live_email_imap_and_threading_test()
    print(json.dumps(email_res, indent=2))

    # Clean out earlier dry_run planned preview rows from trades.json so live ledger only has real Alpaca history
    trades_path = settings.data_dir / "trades.json"
    trades = [t for t in read_json(trades_path, default=[]) if not t.get("dry_run")]
    atomic_write_json(trades_path, trades)

    record_nav_snapshot(settings, broker)
    build_dashboard_data(settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
