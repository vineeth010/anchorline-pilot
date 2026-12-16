"""Alpaca News API ingestion and HTML sanitization (PRD §8)."""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from anchorline.settings import Settings

ALPACA_NEWS_URL = "https://data.alpaca.markets/v1beta1/news"

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_BLOCK_TAG_RE = re.compile(r"</?(p|div|br|li|ul|ol|tr|td|th|h[1-6]|blockquote)\b[^>]*>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_QUOTE_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)


def clean_html_text(raw: str | None) -> str:
    """Strip HTML tags, unescape entities, and normalize quotes/whitespace."""
    if not raw:
        return ""
    text = _SCRIPT_STYLE_RE.sub(" ", raw)
    text = _BLOCK_TAG_RE.sub(" ", text)
    text = _ANY_TAG_RE.sub("", text)
    text = html.unescape(text)
    text = text.translate(_QUOTE_TRANSLATION)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def hash_url(url: str) -> str:
    norm = url.strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def parse_utc_iso(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class NewsItem:
    news_id: str
    source: str
    url: str
    url_hash: str
    headline: str
    published_utc: str
    symbols: list[str]
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_source_slug(raw_source: str | None, fallback: str = "alpaca_news") -> str:
    if not raw_source:
        return fallback
    slug = re.sub(r"[^a-z0-9_]+", "_", raw_source.strip().lower()).strip("_")
    return slug or fallback


def fetch_alpaca_news(
    settings: Settings,
    since_utc: str | None = None,
    now_utc: datetime | None = None,
    max_pages: int = 5,
    max_lookback_hours: float = 18.0,
    timeout_sec: float = 20.0,
) -> tuple[list[NewsItem], str]:
    """Fetch public news articles from Alpaca v1beta1/news since cursor (max 18h look-back).

    Returns (items_oldest_first, new_cursor_utc).
    """
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    earliest_allowed = ref_now - timedelta(hours=max_lookback_hours)

    start_dt = earliest_allowed
    if since_utc:
        try:
            parsed_since = parse_utc_iso(since_utc)
            if parsed_since > earliest_allowed:
                start_dt = parsed_since
        except ValueError:
            pass

    start_iso = start_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    end_iso = ref_now.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    headers = {
        "APCA-API-KEY-ID": settings.alpaca_api_key_id,
        "APCA-API-SECRET-KEY": settings.alpaca_api_secret_key,
        "Accept": "application/json",
    }

    items: list[NewsItem] = []
    seen_ids: set[str] = set()
    page_token: str | None = None
    newest_dt = start_dt

    with requests.Session() as sess:
        for _ in range(max_pages):
            params: dict[str, Any] = {
                "start": start_iso,
                "end": end_iso,
                "sort": "desc",
                "limit": 50,
                "include_content": "true",
                "exclude_contentless": "false",
            }
            if page_token:
                params["page_token"] = page_token

            resp = sess.get(ALPACA_NEWS_URL, headers=headers, params=params, timeout=timeout_sec)
            resp.raise_for_status()
            payload = resp.json()
            raw_news = payload.get("news") or []
            if not raw_news:
                break

            for art in raw_news:
                raw_id = str(art.get("id") or "").strip()
                url = str(art.get("url") or "").strip()
                # PRD §8: URL must be public http(s) and non-empty
                if not raw_id or not url or not (url.startswith("http://") or url.startswith("https://")):
                    continue

                news_id = f"alpaca:{raw_id}"
                if news_id in seen_ids:
                    continue
                seen_ids.add(news_id)

                created_raw = str(art.get("created_at") or art.get("updated_at") or "")
                if not created_raw:
                    continue
                try:
                    pub_dt = parse_utc_iso(created_raw)
                except ValueError:
                    continue
                if pub_dt > newest_dt:
                    newest_dt = pub_dt

                headline = clean_html_text(art.get("headline"))
                summary = clean_html_text(art.get("summary"))
                content = clean_html_text(art.get("content"))
                if not headline:
                    continue

                if content and summary and summary.lower() not in content.lower():
                    combined_text = f"{summary} {content}".strip()
                else:
                    combined_text = content or summary

                if not combined_text:
                    combined_text = headline

                # Keep first ~3,000 clean chars (ample context + fast token budget)
                combined_text = combined_text[:3000].strip()

                raw_syms = art.get("symbols") or []
                syms: list[str] = []
                for s in raw_syms:
                    clean_sym = str(s or "").strip().upper()
                    if clean_sym and clean_sym not in syms:
                        syms.append(clean_sym)

                source_slug = normalize_source_slug(art.get("source"), fallback="alpaca_news")
                items.append(
                    NewsItem(
                        news_id=news_id,
                        source=source_slug,
                        url=url,
                        url_hash=hash_url(url),
                        headline=headline,
                        published_utc=pub_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                        symbols=syms,
                        text=combined_text,
                    )
                )

            page_token = payload.get("next_page_token")
            if not page_token:
                break

    items.sort(key=lambda x: x.published_utc)
    new_cursor = newest_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return items, new_cursor
