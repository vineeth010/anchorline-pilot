"""Step 14 daily evening report and post-pilot final wrap-up report builder/sender (PRD §14)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from anchorline.email_out import send_plain_email
from anchorline.settings import Settings, get_active_rules, load_pilot_config
from anchorline.store import atomic_write_json, ensure_data_files, make_record_id, read_json, utc_now_iso

IST_TZ = ZoneInfo("Asia/Kolkata")
DASHBOARD_URL = "https://vineeth010.github.io/anchorline-pilot/"


def _fmt_signed_pct(val: float) -> str:
    sign = "+" if val >= 0 else ""
    return f"{sign}{val:.2f}%"


def _fmt_signed_usd(val: float) -> str:
    if val >= 0:
        return f"+${val:,.2f}"
    return f"-${abs(val):,.2f}"


def build_report_email(
    settings: Settings,
    now_utc: datetime | None = None,
    is_final_wrapup: bool = False,
) -> tuple[str, str, str]:
    """Build (report_key, subject, body) from persisted data/*.json state (PRD §14)."""
    ensure_data_files(settings)
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_ist = ref_now.astimezone(IST_TZ)
    date_ist_str = now_ist.strftime("%Y-%m-%d")

    pilot = load_pilot_config(settings.repo_root)
    rule_ver, rules, latest_rule_entry = get_active_rules(settings.repo_root)

    meta: dict[str, Any] = read_json(settings.data_dir / "meta.json", default={})
    nav_rows: list[dict[str, Any]] = read_json(settings.data_dir / "nav.json", default=[])
    trades: list[dict[str, Any]] = read_json(settings.data_dir / "trades.json", default=[])
    reports: list[dict[str, Any]] = read_json(settings.data_dir / "reports.json", default=[])
    sources: dict[str, Any] = read_json(settings.data_dir / "sources.json", default={})
    costs: list[dict[str, Any]] = read_json(settings.data_dir / "costs.json", default=[])
    news_seen: list[dict[str, Any]] = read_json(settings.data_dir / "news_seen.json", default=[])

    starting_equity = float(meta.get("starting_equity") or 100000.0)
    latest_nav = nav_rows[-1] if nav_rows else {}
    equity = float(latest_nav.get("equity") or starting_equity)
    cash = float(latest_nav.get("cash") or equity)
    cash_pct = (cash / equity * 100.0) if equity > 0 else 100.0
    port_ret_pct = ((equity - starting_equity) / starting_equity * 100.0) if starting_equity > 0 else 0.0
    spy_ret_pct = float(latest_nav.get("spy_return_pct") or 0.0)

    # Exclude live-broker sanity test trades (test: True); in non-dry-run reports exclude dry_run trades
    eligible_trades = [
        t
        for t in trades
        if not t.get("test") and (settings.dry_run or not t.get("dry_run"))
    ]

    non_dry_reports = [r for r in reports if not r.get("dry_run")]
    if is_final_wrapup:
        since_utc = "1970-01-01T00:00:00Z"
    elif non_dry_reports:
        since_utc = str(non_dry_reports[-1].get("sent_utc") or "1970-01-01T00:00:00Z")
    else:
        since_utc = (ref_now - timedelta(hours=24)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    bought_recent = [
        t
        for t in eligible_trades
        if str(t.get("status") or "").lower() in {"open", "closed", "planned"}
        and str(t.get("entry_time") or t.get("created_utc") or "") > since_utc
    ]
    sold_recent = [
        t
        for t in eligible_trades
        if str(t.get("status") or "").lower() == "closed"
        and str(t.get("exit_time") or "") > since_utc
    ]
    open_trades = [
        t for t in eligible_trades if str(t.get("status") or "").lower() == "open"
    ]
    completed_trades = [
        t for t in eligible_trades if str(t.get("status") or "").lower() == "closed"
    ]

    live_pos_map = {
        str(p.get("symbol") or "").upper(): p for p in (meta.get("live_positions") or [])
    }

    report_kind = "final wrap-up report" if is_final_wrapup else "daily report"
    prefix = "[DRY RUN] " if settings.dry_run else ""
    subject = f"{prefix}Anchorline pilot — {report_kind} — {date_ist_str} — {_fmt_signed_pct(port_ret_pct)}"

    if rule_ver == 1 and not latest_rule_entry.get("changed_by_email_id"):
        rules_line = "version 1 (unchanged)"
    else:
        eff_date = str(latest_rule_entry.get("effective_utc") or "")[:10]
        summary = str(latest_rule_entry.get("summary") or "updated settings")
        rules_line = f"version {rule_ver} (changed {eff_date} by email: {summary})"

    target_count = int(rules.get("trade_target", 20))

    lines: list[str] = [
        f"Portfolio: ${equity:,.2f} ({_fmt_signed_pct(port_ret_pct)} since start) | S&P 500 (SPY) same period: {_fmt_signed_pct(spy_ret_pct)}",
        f"Cash: ${cash:,.2f} ({cash_pct:.1f}%) | Open positions: {len(open_trades)} | Completed trades: {len(completed_trades)} / target {target_count}",
        f"Rules in force: {rules_line}",
        f"Pilot window: {pilot.get('start')} to {pilot.get('end')}",
        "",
    ]

    lines.append("Bought since last report:" if not is_final_wrapup else "Trades entered during pilot:")
    if bought_recent:
        for t in bought_recent:
            planned_tag = " [PLANNED - DRY RUN]" if t.get("status") == "planned" else ""
            lines.append(
                f"- {t['symbol']}{planned_tag} {t['qty']} @ ${float(t['entry_price']):.2f} "
                f"({float(t.get('pct_of_equity_at_entry') or 0.0):.1f}% of portfolio) — {t.get('event_type')}. "
                f"Reason: {t.get('reason')} News: {t.get('news_url')}"
            )
    else:
        lines.append("- None")

    lines.append("")
    lines.append("Sold since last report:" if not is_final_wrapup else "Trades closed during pilot:")
    if sold_recent:
        for t in sold_recent:
            pnl_pct = float(t.get("pnl_pct") or 0.0)
            pnl_usd = float(t.get("pnl_usd") or 0.0)
            days = int(t.get("days_held") or 0)
            lines.append(
                f"- {t['symbol']} {_fmt_signed_pct(pnl_pct)} ({_fmt_signed_usd(pnl_usd)}) "
                f"after {days} day(s) — {t.get('exit_reason')}"
            )
    else:
        lines.append("- None")

    lines.append("")
    lines.append("Still open:")
    if open_trades:
        for t in open_trades:
            sym = str(t["symbol"]).upper()
            lp = live_pos_map.get(sym)
            now_pct = float(lp["unrealized_plpc"]) if lp else 0.0
            entry_d = str(t.get("entry_time") or "")[:10]
            sell_by = str(t.get("must_sell_by") or pilot.get("end") or "")
            lines.append(
                f"- {sym} bought {entry_d}, now {_fmt_signed_pct(now_pct)}, must sell by {sell_by}"
            )
    else:
        lines.append("- None")

    # Quiet day explanation (PRD §14)
    if not bought_recent and not sold_recent:
        checked_since = [
            n for n in news_seen if str(n.get("created_utc") or "") > since_utc
        ]
        closest = meta.get("last_closest_candidate")
        if closest and closest.get("symbol"):
            closest_str = (
                f"closest was {closest['symbol']} "
                f"(score {float(closest.get('signal_score', 0.0)):.2f} vs bar {float(closest.get('threshold', 0.35)):.2f}, "
                f"{closest.get('skip_reason')})"
            )
        else:
            closest_str = "no news item passed pre-AI tradability/liquidity filters"
        lines.append("")
        lines.append(
            f"No trades today because: {len(checked_since)} news item(s) checked since last report, "
            f"none passed every gate; {closest_str}."
        )

    # Source trust changes since last report
    trust_changes: list[str] = []
    for src_name, src_data in sorted(sources.items()):
        for h in src_data.get("history") or []:
            if str(h.get("timestamp_utc") or "") > since_utc:
                trust_changes.append(
                    f"{src_name} {float(h['old']):.2f} -> {float(h['new']):.2f} ({h.get('symbol')})"
                )

    lines.append("")
    lines.append(
        "Source trust changes: " + (", ".join(trust_changes) if trust_changes else "none since last report")
    )

    # Running costs
    yesterday_utc = (ref_now - timedelta(days=1)).strftime("%Y-%m-%d")
    today_utc = ref_now.strftime("%Y-%m-%d")
    recent_cost_row = next(
        (c for c in reversed(costs) if c.get("date") in {today_utc, yesterday_utc}),
        None,
    )
    y_actual = float(recent_cost_row.get("gemini_cost_usd", 0.0)) if recent_cost_row else 0.0
    y_list = float(recent_cost_row.get("list_price_equiv_usd", 0.0)) if recent_cost_row else 0.0
    tot_actual = sum(float(c.get("gemini_cost_usd", 0.0)) for c in costs)
    tot_list = sum(float(c.get("list_price_equiv_usd", 0.0)) for c in costs)

    lines.append(
        f"Running cost (latest day): Gemini ${y_actual:.4f} (list-price equiv ${y_list:.4f}) | "
        f"total to date ${tot_actual:.4f} (list-price equiv ${tot_list:.4f})"
    )

    if meta.get("ai_cap_reached_date") == today_utc:
        lines.append("Note: Daily Gemini call cap (max_ai_calls_per_day) was reached today; extra items skipped until tomorrow.")

    lines.append(f"Dashboard: {DASHBOARD_URL}")
    lines.append("")
    lines.append("Paper trading only. Learning exercise. Not investment advice.")

    report_key = f"final:{pilot.get('end')}" if is_final_wrapup else f"daily:{date_ist_str}"
    return report_key, subject, "\n".join(lines)


def send_daily_report_if_due(
    settings: Settings,
    now_utc: datetime | None = None,
    is_final_wrapup: bool = False,
    force: bool = False,
) -> dict[str, Any] | None:
    """Send the daily (or final post-pilot) report once per report_key (PRD §14, §17 #2)."""
    ensure_data_files(settings)
    reports_path = settings.data_dir / "reports.json"
    reports: list[dict[str, Any]] = read_json(reports_path, default=[])

    report_key, subject, body = build_report_email(
        settings=settings,
        now_utc=now_utc,
        is_final_wrapup=is_final_wrapup,
    )

    if not settings.dry_run and not force:
        already_sent = any(
            r.get("report_key") == report_key and not r.get("dry_run") for r in reports
        )
        if already_sent:
            return None

    # PRD §17 #2: DRY_RUN=1 sends with [DRY RUN] subject prefix to GMAIL_ADDRESS (not REPORT_TO)
    recipient = settings.gmail_address if settings.dry_run else settings.report_to
    msg_id = send_plain_email(
        settings=settings,
        to_address=recipient,
        subject=subject,
        body=body,
    )

    sent_iso = utc_now_iso()
    record = {
        "id": make_record_id("RPT"),
        "created_utc": sent_iso,
        "report_key": report_key,
        "date_ist": report_key.split(":", 1)[-1],
        "sent_utc": sent_iso,
        "to": recipient,
        "subject": subject,
        "body": body,
        "message_id": msg_id,
        "dry_run": settings.dry_run,
        "is_final_wrapup": is_final_wrapup,
    }
    reports.append(record)
    atomic_write_json(reports_path, reports)
    return record
