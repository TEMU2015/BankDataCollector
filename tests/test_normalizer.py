"""core.normalizer 單元測試（全匿名資料）。"""

from decimal import Decimal

from core.normalizer import (
    has_internal_transfer_evidence,
    match_own_account,
    normalize_text,
    parse_amount,
    parse_roc_or_iso_date,
)


def test_normalize_text_nfkc_and_whitespace() -> None:
    assert normalize_text("　ＭＳ３６５　合購\n續約  ") == "MS365 合購 續約"
    assert normalize_text(None) == ""


def test_parse_amount_formats() -> None:
    assert parse_amount("NT$ 1,234") == Decimal("1234")
    assert parse_amount("(560元)") == Decimal("-560")
    assert parse_amount("0") == Decimal("0")
    assert parse_amount("") == Decimal("0")
    assert parse_amount(None) == Decimal("0")


def test_parse_roc_or_iso_date() -> None:
    assert parse_roc_or_iso_date("115/12/21 13:33:15") == "2026-12-21T13:33:15"
    assert parse_roc_or_iso_date("115/12/21") == "2026-12-21"
    assert parse_roc_or_iso_date("2026-12-21 09:05") == "2026-12-21T09:05:00"
    assert parse_roc_or_iso_date("20261221") == "2026-12-21"


def test_match_own_account_exact_and_masked() -> None:
    known = {"000010357029751", "00312830650791"}
    assert match_own_account("10357029751", known) is True
    assert match_own_account("0031*****50791", known) is True
    # 尾碼少於 4 碼不可判定為本人帳號
    assert match_own_account("0031*******791", known) is False
    assert match_own_account("0031*****99999", known) is False


def test_has_internal_transfer_evidence_requires_proof() -> None:
    assert has_internal_transfer_evidence() is False
    assert has_internal_transfer_evidence(counterparty_account="0000000000000", known_own_accounts={"1234567890"}) is False
    assert has_internal_transfer_evidence(has_investment_match=True) is True
    assert has_internal_transfer_evidence(has_bill_payment_match=True) is True
    assert has_internal_transfer_evidence(matched_own_account=True) is True
