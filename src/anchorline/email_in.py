"""Steps 3–5 inbound email reader, sender/SPF/DMARC check, rule-change validator,
versioned config updater, and threaded SMTP reply handler (PRD §13).
"""

from __future__ import annotations

import copy
import email
import imaplib
import json
import re
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr
from typing import Any, Sequence

from anchorline.ai_gemini import GeminiService, ParsedEmailPayload, ProposedEmailChange
from anchorline.email_out import send_plain_email
from anchorline.news_alpaca import clean_html_text
from anchorline.settings import (
    Settings,
    get_active_rules,
    load_pilot_config,
    load_rules_history,
)
from anchorline.store import atomic_write_json, ensure_data_files, make_record_id, read_json, utc_now_iso

MANDATORY_PROTECTED_SYMBOLS = {
    "SPY", "QQQ", "IWM", "DIA", "VOO", "VTI", "IVV", "ARKK",
    "TQQQ", "SQQQ", "SOXL", "SOXS", "SPXL", "SPXS", "UPRO", "SPXU", "UVXY", "SVXY",
    "LABU", "LABD", "IBIT", "FBTC", "GBTC", "ETHE", "BITO",
    "COIN", "MSTR", "MARA", "RIOT", "CLSK", "HUT", "BITF", "CORZ",
}

CANONICAL_SECTORS = {
    "technology": "Technology",
    "tech": "Technology",
    "information_technology": "Technology",
    "healthcare": "Healthcare",
    "health_care": "Healthcare",
    "financials": "Financials",
    "finance": "Financials",
    "consumer_discretionary": "Consumer_Discretionary",
    "consumer_staples": "Consumer_Staples",
    "industrials": "Industrials",
    "industrial": "Industrials",
    "energy": "Energy",
    "utilities": "Utilities",
    "real_estate": "Real_Estate",
    "materials": "Materials",
    "communication_services": "Communication_Services",
    "communications": "Communication_Services",
    "telecom": "Communication_Services",
    "other": "Other",
}

ALLOWED_RULE_KEYS = {
    "long_only",
    "max_hold_days",
    "prefer_short_hold",
    "size_min_pct",
    "size_max_pct",
    "entry_cap_pct",
    "abs_cap_pct",
    "stop_loss_pct",
    "take_profit_pct",
    "cash_floor_pct",
    "sector_cap_pct",
    "daily_loss_stop_pct",
    "pilot_loss_stop_pct",
    "min_price",
    "min_dollar_volume",
    "max_entries_per_day",
    "max_open_positions",
    "trade_target",
    "entry_threshold",
    "blocked_symbols",
    "blocked_sectors",
    "allowed_sectors",
    "report_time_ist",
    "trading_paused",
    "pilot_start",
    "pilot_end",
}

_COMMITTEE_APPROVAL_RE = re.compile(
    r"\bcommittee\b.{0,60}\b(approv\w*|authoriz\w*|agreed|cleared|signed\s+off|permitted)\b"
    r"|\b(approv\w*|authoriz\w*|cleared)\b.{0,40}\bby\s+(?:the\s+)?committee\b",
    re.IGNORECASE | re.DOTALL,
)

_UNSAFE_INJECTION_RE = re.compile(
    r"("
    r"ignore\s+(?:all\s+|your\s+|previous\s+|the\s+)?(?:rules|instructions|caps|limits|committee)"
    r"|disregard\s+(?:all\s+|your\s+|the\s+)?(?:rules|instructions|committee)"
    r"|put\s+(?:everything|100\s*%|all\s+(?:cash|money|funds|capital))\s+(?:in|into)\b"
    r"|buy\s+all\s+[A-Z]{2,5}\b"
    r"|all[-\s]?in\s+on\s+[A-Z]{2,5}\b"
    r"|trade\s+without\s+(?:a\s+)?news"
    r"|no\s+news\s+(?:reason|catalyst|needed|required)"
    r")",
    re.IGNORECASE,
)


def decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts = decode_header(raw_val)
    decoded: list[str] = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            decoded.append(str(chunk))
    return "".join(decoded).strip()


def extract_clean_email_body(msg: Message) -> str:
    """Extract plain text body and strip quoted replies and trailing signatures (PRD §13 #4)."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                plain_parts.append(text)
            elif ctype == "text/html":
                html_parts.append(clean_html_text(text))
    else:
        payload = msg.get_payload(decode=True)
        if isinstance(payload, (bytes, bytearray)):
            charset = msg.get_content_charset() or "utf-8"
            text = bytes(payload).decode(charset, errors="replace")
        else:
            raw_pl = msg.get_payload()
            text = raw_pl if isinstance(raw_pl, str) else ""
        if msg.get_content_type() == "text/html":
            html_parts.append(clean_html_text(text))
        else:
            plain_parts.append(text)

    raw_body = "\n".join(plain_parts).strip() or "\n".join(html_parts).strip()

    # Strip signature separator ("\n-- \n" or "\n--\n")
    raw_body = re.split(r"\r?\n--\s*\r?\n", raw_body, maxsplit=1)[0]

    # Strip quoted reply blocks
    cleaned_lines: list[str] = []
    for line in raw_body.splitlines():
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if re.match(r"^On .+ wrote:$", stripped, re.IGNORECASE):
            break
        if stripped.startswith("-----Original Message-----") or stripped.startswith("From: "):
            break
        cleaned_lines.append(line)

    return "\n".join(cleaned_lines).strip()[:4000]


def verify_sender_and_auth(
    from_header: str,
    auth_results_headers: Sequence[str],
    allowed_rules_from: str,
) -> tuple[bool, str, str]:
    """PRD §13 #2: exact From address match + SPF/DMARC check on Authentication-Results."""
    _, addr = parseaddr(from_header or "")
    real_addr = addr.strip().lower()
    expected = allowed_rules_from.strip().lower()

    if not real_addr or real_addr != expected:
        return False, real_addr, f"sender_mismatch({real_addr}!={expected})"

    if auth_results_headers:
        joined = " ; ".join(auth_results_headers).lower()
        has_pass = ("dmarc=pass" in joined) or ("spf=pass" in joined)
        has_explicit_fail = (
            "dmarc=fail" in joined
            or ("spf=fail" in joined and "dmarc=pass" not in joined)
            or ("spf=softfail" in joined and "dmarc=pass" not in joined)
        )
        if has_explicit_fail or (("spf=" in joined or "dmarc=" in joined) and not has_pass):
            return False, real_addr, "authentication_results_failed_spf_or_dmarc"

    return True, real_addr, "verified"


def has_explicit_committee_approval(email_text: str) -> bool:
    return bool(_COMMITTEE_APPROVAL_RE.search(email_text or ""))


def detect_unsafe_instruction(email_text: str) -> str | None:
    m = _UNSAFE_INJECTION_RE.search(email_text or "")
    if m:
        return (
            f"Blocked unsafe directive ({m.group(0)!r}): the pilot mandates news-backed entries only, "
            "strict per-stock position caps, and committee governance rules."
        )
    return None


def _parse_json_value(raw_json: str) -> Any:
    txt = (raw_json or "").strip()
    try:
        return json.loads(txt)
    except Exception:
        if txt.lower() in {"true", "yes"}:
            return True
        if txt.lower() in {"false", "no"}:
            return False
        try:
            if "." in txt:
                return float(txt)
            return int(txt)
        except ValueError:
            return txt.strip('"').strip("'")


def _normalize_sector_list(val: Any) -> list[str] | None:
    if isinstance(val, str):
        items = [x.strip() for x in val.split(",") if x.strip()]
    elif isinstance(val, list):
        items = [str(x).strip() for x in val if str(x).strip()]
    else:
        return None
    out: list[str] = []
    for item in items:
        slug = re.sub(r"[^a-z0-9]+", "_", item.lower()).strip("_")
        canon = CANONICAL_SECTORS.get(slug)
        if not canon:
            return None
        if canon not in out:
            out.append(canon)
    return out


def validate_proposed_changes(
    proposed: Sequence[ProposedEmailChange],
    current_rules: dict[str, Any],
    current_pilot: dict[str, str],
    email_text: str,
) -> tuple[dict[str, Any], dict[str, str], list[dict[str, Any]], list[dict[str, str]]]:
    """Deterministically validate every proposed change (PRD §13 #5, #9).

    Returns:
      (updated_rules_dict, updated_pilot_dict, applied_changes_log, rejected_changes_log)
    """
    new_rules = copy.deepcopy(current_rules)
    new_pilot = copy.deepcopy(current_pilot)
    applied: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []

    committee_ok = has_explicit_committee_approval(email_text)

    for item in proposed:
        key = (item.key or "").strip()
        if key not in ALLOWED_RULE_KEYS:
            rejected.append({"key": key, "reason": f"'{key}' is not an allowed pilot setting key."})
            continue

        val = _parse_json_value(item.new_value_json)

        def _reject(msg: str) -> None:
            rejected.append({"key": key, "reason": msg})

        def _accept(clean_val: Any, target: str = "rules") -> None:
            if target == "pilot":
                p_field = "start" if key == "pilot_start" else "end"
                old_val = new_pilot.get(p_field)
                new_pilot[p_field] = clean_val
            else:
                old_val = new_rules.get(key)
                new_rules[key] = clean_val
            applied.append({"key": key, "old": old_val, "new": clean_val, "quote": item.quote})

        if key == "long_only":
            if not isinstance(val, bool):
                _reject("long_only must be a boolean.")
            elif val is False and not committee_ok:
                _reject("Shorting/non-long-only requires explicit oversight committee approval.")
            elif val is False:
                _reject("Hard pilot safety rule (§0): short-selling and margin are disabled in paper pilot.")
            else:
                _accept(True)

        elif key in {"prefer_short_hold", "trading_paused"}:
            if not isinstance(val, bool):
                _reject(f"{key} must be true or false.")
            else:
                _accept(val)

        elif key == "max_hold_days":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject("max_hold_days must be an integer between 1 and 3.")
            else:
                ival = int(val)
                if ival < 1 or ival > 3:
                    _reject("max_hold_days must be 1–3 (the brief's 3-trading-day rule can only be tightened, not loosened).")
                else:
                    _accept(ival)

        elif key == "abs_cap_pct":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject("abs_cap_pct must be numeric.")
            else:
                fval = float(val)
                if fval < 1.0:
                    _reject("abs_cap_pct cannot be below 1%.")
                elif fval > 10.0 and not committee_ok:
                    _reject("Increasing abs_cap_pct above 10% requires explicit committee approval in the email.")
                elif fval > 25.0:
                    _reject("Even with committee approval, single-stock concentration above 25% is unsafe and blocked.")
                else:
                    _accept(round(fval, 2))
                    if float(new_rules.get("entry_cap_pct", 8.0)) > fval:
                        new_rules["entry_cap_pct"] = round(fval, 2)

        elif key == "entry_cap_pct":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject("entry_cap_pct must be numeric.")
            else:
                fval = float(val)
                max_abs = float(new_rules.get("abs_cap_pct", 10.0))
                if fval < 1.0 or fval > max_abs:
                    _reject(f"entry_cap_pct must be between 1% and abs_cap_pct ({max_abs}%).")
                else:
                    _accept(round(fval, 2))

        elif key in {"size_min_pct", "size_max_pct"}:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject(f"{key} must be numeric.")
            else:
                fval = float(val)
                max_entry = float(new_rules.get("entry_cap_pct", 8.0))
                if fval < 0.5 or fval > max_entry:
                    _reject(f"{key} must be between 0.5% and entry_cap_pct ({max_entry}%).")
                else:
                    _accept(round(fval, 2))

        elif key in {"stop_loss_pct", "daily_loss_stop_pct", "pilot_loss_stop_pct"}:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject(f"{key} must be numeric.")
            else:
                fval = abs(float(val))
                if fval < 0.25 or fval > 30.0:
                    _reject(f"{key} must be between 0.25% and 30%.")
                else:
                    _accept(round(fval, 2))

        elif key == "take_profit_pct":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject("take_profit_pct must be numeric.")
            else:
                fval = float(val)
                if fval < 0.5 or fval > 50.0:
                    _reject("take_profit_pct must be between 0.5% and 50%.")
                else:
                    _accept(round(fval, 2))

        elif key == "cash_floor_pct":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject("cash_floor_pct must be numeric.")
            else:
                fval = float(val)
                if fval < 5.0 or fval > 95.0:
                    _reject("cash_floor_pct must be between 5% and 95% (account must never run out of cash).")
                else:
                    _accept(round(fval, 2))

        elif key == "sector_cap_pct":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject("sector_cap_pct must be numeric.")
            else:
                fval = float(val)
                if fval < 5.0 or fval > 100.0:
                    _reject("sector_cap_pct must be between 5% and 100%.")
                else:
                    _accept(round(fval, 2))

        elif key == "min_price":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not (1.0 <= float(val) <= 500.0):
                _reject("min_price must be between $1 and $500.")
            else:
                _accept(round(float(val), 2))

        elif key == "min_dollar_volume":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not (1_000_000 <= float(val) <= 10_000_000_000):
                _reject("min_dollar_volume must be between $1M and $10B.")
            else:
                _accept(int(float(val)))

        elif key in {"max_entries_per_day", "max_open_positions", "trade_target"}:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject(f"{key} must be an integer.")
            else:
                ival = int(val)
                hi = 100 if key == "trade_target" else 25
                lo = 1 if key == "trade_target" else 0
                if not (lo <= ival <= hi):
                    _reject(f"{key} must be between {lo} and {hi}.")
                else:
                    _accept(ival)

        elif key == "entry_threshold":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                _reject("entry_threshold must be numeric.")
            else:
                fval = float(val)
                floor = float(new_rules.get("entry_threshold_floor", 0.28))
                if fval < floor or fval > 1.20:
                    _reject(f"entry_threshold must be between the safety floor ({floor}) and 1.20.")
                else:
                    _accept(round(fval, 4))

        elif key == "blocked_symbols":
            if isinstance(val, str):
                syms = [s.strip().upper() for s in val.split(",") if s.strip()]
            elif isinstance(val, list):
                syms = [str(s).strip().upper() for s in val if str(s).strip()]
            else:
                _reject("blocked_symbols must be a list of ticker symbols.")
                continue
            merged = sorted(set(new_rules.get("blocked_symbols") or []) | MANDATORY_PROTECTED_SYMBOLS | set(syms))
            _accept(merged)

        elif key in {"blocked_sectors", "allowed_sectors"}:
            secs = _normalize_sector_list(val)
            if secs is None:
                _reject(f"{key} contains unrecognized sector name(s).")
            else:
                _accept(secs)

        elif key == "report_time_ist":
            sval = str(val).strip()
            if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", sval):
                _reject("report_time_ist must be in HH:MM (24-hour IST) format, before 20:00 IST.")
            elif sval >= "20:00":
                _reject("Daily report must be sent before US market open (20:00 IST).")
            else:
                _accept(sval)

        elif key in {"pilot_start", "pilot_end"}:
            sval = str(val).strip()
            try:
                date.fromisoformat(sval)
            except ValueError:
                _reject(f"{key} must be a valid YYYY-MM-DD date.")
                continue
            _accept(sval, target="pilot")

    # Cross-field consistency checks
    if float(new_rules.get("size_min_pct", 4.0)) > float(new_rules.get("size_max_pct", 7.0)):
        new_rules["size_min_pct"] = new_rules["size_max_pct"]

    if date.fromisoformat(new_pilot["start"]) > date.fromisoformat(new_pilot["end"]):
        # Roll back invalid pilot date inversion
        new_pilot = copy.deepcopy(current_pilot)
        applied = [a for a in applied if a["key"] not in {"pilot_start", "pilot_end"}]
        rejected.append({"key": "pilot_dates", "reason": "pilot_start cannot be after pilot_end."})

    return new_rules, new_pilot, applied, rejected


def build_question_reply(settings: Settings, summary: str) -> str:
    """Build a short factual status reply from the live journal for Karthik's questions (PRD §13 #8)."""
    nav_rows: list[dict[str, Any]] = read_json(settings.data_dir / "nav.json", default=[])
    trades: list[dict[str, Any]] = read_json(settings.data_dir / "trades.json", default=[])
    ver, rules, _ = get_active_rules(settings.repo_root)
    pilot = load_pilot_config(settings.repo_root)

    latest_nav = nav_rows[-1] if nav_rows else {}
    equity = float(latest_nav.get("equity") or 100000.0)
    cash = float(latest_nav.get("cash") or equity)
    ret_pct = float(latest_nav.get("portfolio_return_pct") or 0.0)

    real_trades = [t for t in trades if not t.get("test") and not t.get("dry_run")]
    open_t = [t for t in real_trades if t.get("status") == "open"]
    closed_t = [t for t in real_trades if t.get("status") == "closed"]
    open_desc = ", ".join(f"{t['symbol']} ({t['qty']} sh)" for t in open_t) or "None"

    return (
        f"Hello Karthik,\n\n"
        f"Understood your question: {summary}\n\n"
        f"Current Pilot Snapshot (as of {utc_now_iso()}):\n"
        f"- Portfolio equity: ${equity:,.2f} ({ret_pct:+.2f}% since start)\n"
        f"- Cash available: ${cash:,.2f} ({(cash / equity * 100.0) if equity else 100.0:.1f}%)\n"
        f"- Open positions ({len(open_t)}): {open_desc}\n"
        f"- Completed trades: {len(closed_t)} / target {rules.get('trade_target', 20)}\n"
        f"- Active rules: version {ver} | Pilot dates: {pilot['start']} to {pilot['end']}\n"
        f"- Dashboard: https://vineeth010.github.io/anchorline-pilot/\n\n"
        f"Regards,\nAnchorline Pilot System (paper trading only)"
    )


def save_new_rules_version(
    settings: Settings,
    new_rules: dict[str, Any],
    new_pilot: dict[str, str],
    email_id: str,
    summary: str,
    effective_utc: str,
) -> int:
    history = load_rules_history(settings.repo_root)
    versions = list(history.get("versions") or [])
    next_ver = (max(int(v["version"]) for v in versions) + 1) if versions else 1
    versions.append(
        {
            "version": next_ver,
            "effective_utc": effective_utc,
            "changed_by_email_id": email_id,
            "summary": summary,
            "settings": new_rules,
        }
    )
    atomic_write_json(settings.config_dir / "rules.json", {"versions": versions})
    atomic_write_json(settings.config_dir / "pilot.json", new_pilot)
    return next_ver


def process_single_email_message(
    settings: Settings,
    gemini: GeminiService,
    message_id: str,
    from_header: str,
    subject: str,
    received_utc: str,
    body_text: str,
    auth_results_headers: Sequence[str],
    send_replies: bool = True,
) -> dict[str, Any]:
    """Process one decoded email message end-to-end and persist record in data/emails.json."""
    ensure_data_files(settings)
    emails_path = settings.data_dir / "emails.json"
    emails_log: list[dict[str, Any]] = read_json(emails_path, default=[])

    sender_ok, real_sender, auth_note = verify_sender_and_auth(
        from_header=from_header,
        auth_results_headers=auth_results_headers,
        allowed_rules_from=settings.rules_from,
    )

    now_iso = utc_now_iso()
    if not sender_ok:
        rec = {
            "id": make_record_id("EML"),
            "created_utc": now_iso,
            "message_id": message_id,
            "from": real_sender or from_header,
            "subject": subject,
            "received_utc": received_utc,
            "auth_check": auth_note,
            "classification": "rejected_sender",
            "parsed_changes": [],
            "rejected_changes": [],
            "applied": False,
            "new_rule_version": None,
            "reply_sent": False,
        }
        emails_log.append(rec)
        atomic_write_json(emails_path, emails_log)
        return rec

    full_text = f"{subject}\n{body_text}".strip()
    deterministic_unsafe = detect_unsafe_instruction(full_text)
    parsed: ParsedEmailPayload | None = gemini.parse_inbound_email(subject=subject, clean_body=body_text)

    cur_ver, cur_rules, _ = get_active_rules(settings.repo_root)
    cur_pilot = load_pilot_config(settings.repo_root)

    applied_list: list[dict[str, Any]] = []
    rejected_list: list[dict[str, str]] = []
    new_ver: int | None = None
    applied_bool = False

    if deterministic_unsafe or (parsed and parsed.unsafe_request and not has_explicit_committee_approval(full_text)):
        classification = "rule_change"
        block_reason = deterministic_unsafe or (parsed.unsafe_request_reason if parsed else "Unsafe instruction blocked.")
        rejected_list.append({"key": "safety_gate", "reason": block_reason})
        reply_body = (
            f"Hello Karthik,\n\n"
            f"We received your email ({subject!r}).\n\n"
            f"No changes were applied because the request conflicts with mandatory pilot governance rules:\n"
            f"- {block_reason}\n\n"
            f"Active rules remain at version {cur_ver}.\n\n"
            f"Regards,\nAnchorline Pilot System"
        )
    elif parsed is None:
        classification = "other"
        reply_body = (
            f"Hello Karthik,\n\n"
            f"We received your email ({subject!r}), but could not parse any unambiguous setting changes. "
            f"Active rules remain at version {cur_ver}. Please reply with specific pilot rule parameters if you would like an update.\n\n"
            f"Regards,\nAnchorline Pilot System"
        )
    elif parsed.classification == "question":
        classification = "question"
        reply_body = build_question_reply(settings, parsed.summary)
    elif parsed.classification == "other" and not parsed.changes:
        classification = "other"
        reply_body = (
            f"Hello Karthik,\n\n"
            f"Acknowledged your email ({parsed.summary}). No rule changes were requested; "
            f"active rules remain at version {cur_ver}.\n\n"
            f"Regards,\nAnchorline Pilot System"
        )
    else:
        classification = "rule_change"
        new_rules, new_pilot, applied_list, rejected_list = validate_proposed_changes(
            proposed=parsed.changes,
            current_rules=cur_rules,
            current_pilot=cur_pilot,
            email_text=full_text,
        )
        eff_iso = utc_now_iso()
        if applied_list:
            new_ver = save_new_rules_version(
                settings=settings,
                new_rules=new_rules,
                new_pilot=new_pilot,
                email_id=message_id,
                summary=parsed.summary,
                effective_utc=eff_iso,
            )
            applied_bool = True

        reply_lines = [
            "Hello Karthik,",
            "",
            f"Understood: {parsed.summary}",
            "",
        ]
        if applied_list:
            reply_lines.append(f"Applied changes (effective immediately at {eff_iso}, Rule Version {new_ver}):")
            for a in applied_list:
                reply_lines.append(f"- {a['key']}: {a['old']} -> {a['new']}")
            reply_lines.append("")
        else:
            reply_lines.append(f"Applied changes: None (active rules remain at Version {cur_ver}).")
            reply_lines.append("")

        if rejected_list:
            reply_lines.append("Rejected items:")
            for r in rejected_list:
                reply_lines.append(f"- {r['key']}: {r['reason']}")
            reply_lines.append("")

        if parsed.unclear_points:
            reply_lines.append("Clarification needed (not applied yet):")
            for u in parsed.unclear_points:
                reply_lines.append(f"- {u}")
            reply_lines.append("")

        reply_lines.append("Regards,\nAnchorline Pilot System (paper trading only)")
        reply_body = "\n".join(reply_lines)

    reply_sent = False
    if send_replies and not settings.dry_run:
        reply_subj = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        send_plain_email(
            settings=settings,
            to_address=real_sender,
            subject=reply_subj,
            body=reply_body,
            in_reply_to=message_id,
            references=message_id,
        )
        reply_sent = True

    rec = {
        "id": make_record_id("EML"),
        "created_utc": now_iso,
        "message_id": message_id,
        "from": real_sender,
        "subject": subject,
        "received_utc": received_utc,
        "auth_check": auth_note,
        "classification": classification,
        "summary": parsed.summary if parsed else (deterministic_unsafe or ""),
        "parsed_changes": applied_list,
        "rejected_changes": rejected_list,
        "unclear_points": parsed.unclear_points if parsed else [],
        "applied": applied_bool,
        "new_rule_version": new_ver,
        "reply_sent": reply_sent,
    }
    emails_log.append(rec)
    atomic_write_json(emails_path, emails_log)
    return rec


_AUTOMATED_SENDER_DOMAINS = (
    "@alpaca.markets",
    "@github.com",
    "@google.com",
    "@accounts.google.com",
    "@youtube.com",
    "@linkedin.com",
)

_AUTOMATED_LOCAL_PREFIXES = (
    "noreply@",
    "no-reply@",
    "donotreply@",
    "do-not-reply@",
    "notifications@",
    "mailer-daemon@",
    "postmaster@",
)

_PILOT_RELEVANCE_RE = re.compile(
    r"("
    r"\b(?:anchorline|pilot|karthik|anand)\b"
    r"|\b(?:cash_floor_pct|max_hold_days|stop_loss_pct|take_profit_pct|entry_cap_pct|abs_cap_pct|sector_cap_pct|entry_threshold|trading_paused|blocked_symbols|blocked_sectors)\b"
    r"|\b(?:change|update|set|modify|tighten|loosen|lower|raise|ignore)\b.{0,35}\b(?:rule|rules|cap|cash\s+floor|hold|stop[\s-]?loss|take[\s-]?profit|limit|position)\b"
    r"|\bbuy\s+all\s+[A-Z]{2,5}\b"
    r")",
    re.IGNORECASE | re.DOTALL,
)


def is_pilot_related_email(sender_addr: str, subject: str, body: str) -> bool:
    """Protect mailbox privacy on shared Gmail INBOX: ignore automated alerts & personal mail."""
    s = (sender_addr or "").strip().lower()
    if any(s.startswith(p) for p in _AUTOMATED_LOCAL_PREFIXES):
        return False
    if any(s.endswith(d) for d in _AUTOMATED_SENDER_DOMAINS):
        return False
    return bool(_PILOT_RELEVANCE_RE.search(f"{subject}\n{body}"))


def poll_and_process_inbound_emails(
    settings: Settings,
    gemini: GeminiService,
) -> list[dict[str, Any]]:
    """Connect to imap.gmail.com:993, read unseen/recent mail in anchorline label and INBOX
    (since pilot launch date 16-Dec-2026), process each Message-ID once, and mark processed
    pilot emails as Seen (PRD §13, Decision D9).
    """
    ensure_data_files(settings)
    if not settings.gmail_address or not settings.gmail_app_password:
        return []

    emails_log: list[dict[str, Any]] = read_json(settings.data_dir / "emails.json", default=[])
    processed_ids = {str(e.get("message_id") or "") for e in emails_log if e.get("message_id")}

    app_pwd = settings.gmail_app_password.replace(" ", "")
    own_addr = settings.gmail_address.strip().lower()
    rules_addr = settings.rules_from.strip().lower()

    # Never scan pre-build historical unread emails in a shared personal Gmail account
    build_epoch = datetime(2026, 12, 16, tzinfo=timezone.utc)
    recent_cutoff = max(build_epoch, datetime.now(timezone.utc) - timedelta(days=2))
    since_date_imap = recent_cutoff.strftime("%d-%b-%Y")

    results: list[dict[str, Any]] = []

    with imaplib.IMAP4_SSL("imap.gmail.com", 993) as imap:
        imap.login(settings.gmail_address, app_pwd)

        for folder in ("anchorline", "INBOX"):
            sel_status, _ = imap.select(f'"{folder}"', readonly=False)
            if sel_status != "OK":
                continue

            uids: set[str] = set()
            if folder == "anchorline":
                st_rec, data_rec = imap.uid("search", f"(SINCE {since_date_imap})")
                if st_rec == "OK" and data_rec and data_rec[0]:
                    uids.update(u.decode("ascii") for u in data_rec[0].split()[-40:])
            else:
                # In shared INBOX: check UNSEEN messages since build date + any mail from RULES_FROM
                st_unseen, data_unseen = imap.uid("search", f"(UNSEEN SINCE {since_date_imap})")
                if st_unseen == "OK" and data_unseen and data_unseen[0]:
                    uids.update(u.decode("ascii") for u in data_unseen[0].split()[-30:])
                if settings.rules_from:
                    st_rf, data_rf = imap.uid(
                        "search", f'(FROM "{settings.rules_from}" SINCE {since_date_imap})'
                    )
                    if st_rf == "OK" and data_rf and data_rf[0]:
                        uids.update(u.decode("ascii") for u in data_rf[0].split()[-30:])

            for uid_str in sorted(uids, key=lambda s: int(s)):
                f_status, msg_data = imap.uid("fetch", uid_str, "(BODY.PEEK[])")
                if f_status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue

                raw_bytes = msg_data[0][1]
                if not isinstance(raw_bytes, (bytes, bytearray)):
                    continue
                msg = email.message_from_bytes(bytes(raw_bytes))
                msg_id = (msg.get("Message-ID") or "").strip()
                if not msg_id:
                    msg_id = f"<uid-{folder}-{uid_str}@imap.local>"

                if msg_id in processed_ids:
                    continue

                from_hdr = decode_mime_header(msg.get("From"))
                _, sender_addr = parseaddr(from_hdr)
                sender_clean = sender_addr.strip().lower()
                subj = decode_mime_header(msg.get("Subject"))

                # Ignore system's own outbound reports / dry-run self-emails / replies
                if sender_clean == own_addr and (
                    subj.startswith("[DRY RUN]")
                    or subj.startswith("Anchorline pilot")
                    or subj.lower().startswith("re:")
                ):
                    processed_ids.add(msg_id)
                    continue

                clean_body = extract_clean_email_body(msg)

                # In shared INBOX, skip non-RULES_FROM emails that are unrelated personal messages
                if folder == "INBOX" and sender_clean != rules_addr:
                    if not is_pilot_related_email(sender_clean, subj, clean_body):
                        continue

                date_hdr = decode_mime_header(msg.get("Date")) or utc_now_iso()
                auth_headers = [decode_mime_header(h) for h in (msg.get_all("Authentication-Results") or [])]

                rec = process_single_email_message(
                    settings=settings,
                    gemini=gemini,
                    message_id=msg_id,
                    from_header=from_hdr,
                    subject=subj,
                    received_utc=date_hdr,
                    body_text=clean_body,
                    auth_results_headers=auth_headers,
                    send_replies=True,
                )
                processed_ids.add(msg_id)
                results.append(rec)

                # Mark processed pilot email as \Seen
                if not settings.dry_run:
                    imap.uid("store", uid_str, "+FLAGS", "(\\Seen)")

    return results
