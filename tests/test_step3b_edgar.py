"""Unit tests for SEC EDGAR Form 8-K Atom title/item parsing and XBRL/HTML prose cleaning."""

from __future__ import annotations

from anchorline.news_edgar import (
    _clean_edgar_document_html,
    parse_edgar_summary_items,
    parse_edgar_title,
)


def test_parse_edgar_title_extracts_company_and_10_digit_cik() -> None:
    parsed = parse_edgar_title("8-K - APPLE INC (0000320193) (Filer)")
    assert parsed == ("APPLE INC", "0000320193")

    parsed_amend = parse_edgar_title("8-K/A - Eli Lilly & Co (59478) (Filer)")
    assert parsed_amend == ("Eli Lilly & Co", "0000059478")

    # Non-filer or non-8K title
    assert parse_edgar_title("4 - DOE JOHN (0001234567) (Reporting)") is None


def test_parse_edgar_summary_items() -> None:
    summary = (
        "<b>Filed:</b> 2026-12-17 <b>AccNo:</b> 0001193125-26-123456<br>"
        "Item 2.02: Results of Operations and Financial Condition<br>"
        "Item 9.01: Financial Statements and Exhibits"
    )
    items = parse_edgar_summary_items(summary)
    assert ("2.02", "Results of Operations and Financial Condition") in items
    assert ("9.01", "Financial Statements and Exhibits") in items


def test_clean_edgar_document_html_strips_xbrl_hidden_header() -> None:
    raw = """
    <html><body>
    <ix:header><ix:hidden>0000320193 dei:EntityRegistrantName APPLE INC</ix:hidden></ix:header>
    <div>UNITED STATES SECURITIES AND EXCHANGE COMMISSION Washington D.C. 20549 FORM 8-K CURRENT REPORT
    Pursuant to Section 13 or 15(d) of the Securities Exchange Act of 1934</div>
    <p>Item 1.01 Entry into a Material Definitive Agreement.</p>
    <p>On December 16, 2026, Apple Inc. entered into a five-year $4.2 billion supply agreement.</p>
    </body></html>
    """
    cleaned = _clean_edgar_document_html(raw)
    assert "dei:EntityRegistrantName" not in cleaned
    assert "Item 1.01 Entry into a Material Definitive Agreement." in cleaned
    assert "Apple Inc. entered into a five-year $4.2 billion supply agreement." in cleaned
