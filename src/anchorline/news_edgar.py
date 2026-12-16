"""SEC EDGAR Form 8-K Atom feed + primary filing / Exhibit 99.1 prose extractor (PRD §8, Decision D8).

Complies strictly with SEC EDGAR fair-access guidelines:
- Sends mandatory SEC_USER_AGENT header on every request.
- Caches company_tickers.json locally for 24h.
- Throttles requests to <= 4.5 req/s (0.22s minimum interval).
- Only downloads filing prose for unseen US-listed tickers with material 8-K items.
"""

from __future__ import annotations

import re
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from anchorline.news_alpaca import NewsItem, clean_html_text, hash_url, parse_utc_iso
from anchorline.settings import Settings
from anchorline.store import atomic_write_json, read_json

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_8K_ATOM_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar"
    "?action=getcurrent&type=8-K&company=&dateb=&owner=include&start=0&count=40&output=atom"
)

MATERIAL_8K_ITEMS = {"1.01", "2.01", "2.02", "3.02", "5.02", "7.01", "8.01"}
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}

_TITLE_CIK_RE = re.compile(r"8-K(?:/A)?\s*-\s*(.+?)\s*\((\d{1,10})\)\s*\(Filer\)", re.IGNORECASE)
_ACCESSION_RE = re.compile(r"(\d{10}-\d{2}-\d{6})")
_ITEM_RE = re.compile(r"Item\s+(\d+\.\d{2})\s*:\s*([^<\n]+)", re.IGNORECASE)
_XBRL_HIDDEN_RE = re.compile(
    r"<(ix:header|ix:hidden|xbrli:context|xbrli:unit)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)


class _SecThrottler:
    def __init__(self, min_interval_sec: float = 0.22) -> None:
        self.min_interval = min_interval_sec
        self._last = 0.0

    def wait(self) -> None:
        elapsed = time.monotonic() - self._last
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last = time.monotonic()


def parse_edgar_title(title: str) -> tuple[str, str] | None:
    """Extract (company_name, cik_10digit) from Atom entry title."""
    m = _TITLE_CIK_RE.search(title or "")
    if not m:
        return None
    company = re.sub(r"\s+", " ", m.group(1)).strip()
    cik = m.group(2).zfill(10)
    return company, cik


def parse_edgar_summary_items(summary_html: str) -> list[tuple[str, str]]:
    """Extract [(item_code, item_label), ...] from Atom entry summary."""
    cleaned = summary_html or ""
    matches = _ITEM_RE.findall(cleaned)
    return [(code.strip(), re.sub(r"\s+", " ", lbl).strip()) for code, lbl in matches]


def load_or_refresh_cik_map(
    settings: Settings,
    session: requests.Session,
    throttler: _SecThrottler,
    max_cache_hours: float = 24.0,
) -> dict[str, dict[str, str]]:
    """Return {cik_10digit: {'ticker': 'AAPL', 'title': 'Apple Inc.'}} cached in temp dir."""
    _ = settings
    cache_path: Path = Path(tempfile.gettempdir()) / "anchorline_sec_cik_tickers.json"
    if cache_path.exists():
        age_sec = time.time() - cache_path.stat().st_mtime
        if age_sec < max_cache_hours * 3600:
            cached = read_json(cache_path, default={})
            if isinstance(cached, dict) and cached:
                return cached

    throttler.wait()
    resp = session.get(SEC_TICKERS_URL, timeout=20.0)
    resp.raise_for_status()
    raw = resp.json()

    cik_map: dict[str, dict[str, str]] = {}
    for entry in (raw.values() if isinstance(raw, dict) else raw):
        cik_str = str(entry.get("cik_str") or "").strip()
        ticker = str(entry.get("ticker") or "").strip().upper()
        title = str(entry.get("title") or "").strip()
        if not cik_str or not ticker:
            continue
        cik10 = cik_str.zfill(10)
        # Prefer primary common ticker (avoid overwriting 'AAPL' with warrant/preferred like 'AAPL-P')
        if cik10 not in cik_map or ("-" not in ticker and "-" in cik_map[cik10]["ticker"]):
            cik_map[cik10] = {"ticker": ticker, "title": title}

    if cik_map:
        atomic_write_json(cache_path, cik_map)
    return cik_map


def _clean_edgar_document_html(raw_html: str) -> str:
    stripped_xbrl = _XBRL_HIDDEN_RE.sub(" ", raw_html)
    text = clean_html_text(stripped_xbrl)
    # Trim standard SEC cover-page boilerplate if Item / press release text appears after it
    m = re.search(r"\b(Item\s+[1-8]\.\d{2}\b|FOR\s+IMMEDIATE\s+RELEASE)", text, re.IGNORECASE)
    if m and m.start() > 120:
        text = text[m.start() :]
    return text[:2600].strip()


def _fetch_filing_prose(
    index_url: str,
    session: requests.Session,
    throttler: _SecThrottler,
) -> tuple[str, str]:
    """Fetch opening prose from Exhibit 99.1 (if present) or primary 8-K HTML document.

    Returns (clean_prose, best_public_url).
    """
    base_dir = index_url.rsplit("/", 1)[0]
    index_json_url = f"{base_dir}/index.json"

    throttler.wait()
    idx_resp = session.get(index_json_url, timeout=15.0)
    if idx_resp.status_code != 200:
        return "", index_url

    items = ((idx_resp.json().get("directory") or {}).get("item")) or []
    html_files: list[str] = []
    ex99_files: list[str] = []

    for it in items:
        name = str(it.get("name") or "")
        lower = name.lower()
        if not lower.endswith((".htm", ".html", ".txt")):
            continue
        if any(
            tag in lower
            for tag in ("-index.htm", "-index.html", "-index-headers", "filingsummary", "r1.htm", "r2.htm")
        ):
            continue
        if re.match(r"^\d{10}-?\d{2}-?\d{6}\.txt$", lower) or re.match(r"^\d{18}\.txt$", lower):
            continue
        if any(k in lower for k in ("ex99", "ex-99", "ex_99", "99-1", "99_1", "press")):
            ex99_files.append(name)
        elif lower.endswith((".htm", ".html")):
            html_files.append(name)

    chosen_docs = (ex99_files[:1] + html_files[:1])[:2]
    snippets: list[str] = []
    doc_url = index_url

    for doc_name in chosen_docs:
        target_url = f"{base_dir}/{doc_name}"
        throttler.wait()
        # Stream first ~64 KB so inline-XBRL filings return fast
        with session.get(target_url, stream=True, timeout=15.0) as d_resp:
            if d_resp.status_code != 200:
                continue
            chunks: list[bytes] = []
            total = 0
            for chunk in d_resp.iter_content(chunk_size=16384):
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total >= 65536:
                    break
            raw_text = b"".join(chunks).decode("utf-8", errors="replace")
            cleaned = _clean_edgar_document_html(raw_text)
            if len(cleaned) >= 80:
                snippets.append(cleaned)
                if doc_url == index_url:
                    doc_url = target_url
                if len(" ".join(snippets)) >= 2000:
                    break

    return " ".join(snippets)[:2600].strip(), index_url


def fetch_edgar_8k_news(
    settings: Settings,
    now_utc: datetime | None = None,
    max_lookback_hours: float = 18.0,
    max_doc_fetches: int = 10,
) -> list[NewsItem]:
    """Fetch recent Form 8-K filings for US-listed companies from SEC EDGAR Atom feed."""
    if not settings.sec_user_agent:
        return []

    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref_now - timedelta(hours=max_lookback_hours)

    seen_rows: list[dict[str, Any]] = read_json(settings.data_dir / "news_seen.json", default=[])
    seen_ids = {str(r.get("news_id") or "") for r in seen_rows}

    throttler = _SecThrottler(min_interval_sec=0.22)
    headers = {
        "User-Agent": settings.sec_user_agent,
        "Accept": "application/atom+xml,application/json,text/html,*/*",
    }

    results: list[NewsItem] = []
    doc_fetches = 0

    with requests.Session() as sess:
        sess.headers.update(headers)
        cik_map = load_or_refresh_cik_map(settings, sess, throttler)

        throttler.wait()
        feed_resp = sess.get(SEC_8K_ATOM_URL, timeout=20.0)
        feed_resp.raise_for_status()

        root = ET.fromstring(feed_resp.content)
        for entry in root.findall("a:entry", ATOM_NS):
            title = entry.findtext("a:title", default="", namespaces=ATOM_NS).strip()
            parsed_title = parse_edgar_title(title)
            if not parsed_title:
                continue
            company_raw, cik10 = parsed_title

            mapped = cik_map.get(cik10)
            if not mapped:
                continue
            ticker = mapped["ticker"]
            company_title = mapped.get("title") or company_raw

            link_el = entry.find("a:link", ATOM_NS)
            index_url = (link_el.get("href") if link_el is not None else "") or ""
            if not index_url.startswith("https://www.sec.gov/"):
                continue

            updated_raw = entry.findtext("a:updated", default="", namespaces=ATOM_NS).strip()
            try:
                pub_dt = parse_utc_iso(updated_raw)
            except ValueError:
                continue
            if pub_dt < cutoff:
                continue

            summary_raw = entry.findtext("a:summary", default="", namespaces=ATOM_NS)
            acc_match = _ACCESSION_RE.search(index_url) or _ACCESSION_RE.search(summary_raw)
            acc_no = acc_match.group(1) if acc_match else hash_url(index_url)
            news_id = f"edgar:{acc_no}"
            if news_id in seen_ids:
                continue

            items_found = parse_edgar_summary_items(summary_raw)
            item_codes = {code for code, _ in items_found}
            if item_codes and not (item_codes & MATERIAL_8K_ITEMS):
                continue

            if doc_fetches >= max_doc_fetches:
                break

            prose, public_url = _fetch_filing_prose(index_url, sess, throttler)
            doc_fetches += 1
            if len(prose) < 60:
                continue

            items_desc = ", ".join(f"Item {c} ({lbl})" for c, lbl in items_found[:3]) or "Form 8-K"
            headline = f"{company_title} ({ticker}) SEC Form 8-K: {items_desc}"
            full_text = f"{company_title} ({ticker}) filed Form 8-K ({items_desc}). {prose}"[:3000]

            results.append(
                NewsItem(
                    news_id=news_id,
                    source="edgar_8k",
                    url=public_url,
                    url_hash=hash_url(public_url),
                    headline=headline,
                    published_utc=pub_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                    symbols=[ticker],
                    text=full_text,
                )
            )

    results.sort(key=lambda x: x.published_utc)
    return results
