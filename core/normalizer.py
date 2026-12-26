"""共用資料正規化、去重雜湊與關鍵字自動分類工具。"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from core.categories import (
    CAT_ETICKET_TOPUP,
    CAT_REFUND,
    CAT_UNCATEGORIZED,
    INTERNAL_TRANSFER_CATEGORIES,
    MERCHANT_RULES,
    CategoryRule,
)

# 向下相容別名，規則與類別常數統一由 categories.py 管理
DEFAULT_RULES = MERCHANT_RULES


@dataclass
class TransactionRecord:
    """跨銀行／票證共用的標準化交易明細。"""

    account_key: str
    tx_datetime: str
    tx_type: str
    amount: Decimal
    raw_description: str
    merchant_name: str
    balance_after: Decimal | None = None
    location: str = ""
    category: str = CAT_UNCATEGORIZED
    is_internal_transfer: bool = False
    extra: dict[str, Any] = field(default_factory=dict)
    dedup_hash: str = ""

    def with_dedup_hash(self, occurrence_index: int = 0) -> "TransactionRecord":
        # 固定以原始同步描述計算去重雜湊，避免修改 code_resolver/code_map 後重新同步產生重複紀錄
        self.dedup_hash = compute_dedup_hash(
            account_key=self.account_key,
            tx_datetime=self.tx_datetime,
            amount=self.amount,
            description=self.raw_description or self.merchant_name,
            balance_after=self.balance_after,
            occurrence_index=occurrence_index,
        )
        return self


def normalize_text(value: str | None) -> str:
    """進行 Unicode NFKC 正規化（全形轉半形）並壓縮多餘空白。"""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    return re.sub(r"\s+", " ", text).strip()


def mask_card_no(card_no: str) -> str:
    """遮罩卡號，僅保留末四碼供辨識與對帳。"""
    cleaned = re.sub(r"\s+", "", card_no or "")
    if len(cleaned) <= 4:
        return "*" * len(cleaned)
    return f"****{cleaned[-4:]}"


def parse_amount(value: str | int | float | Decimal | None) -> Decimal:
    """將各家格式不一的金額文字轉為 Decimal（支援千分位、NT$、括號負數）。"""
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))

    text = normalize_text(value)
    if not text:
        return Decimal("0")

    is_negative = text.startswith("(") and text.endswith(")")
    cleaned = text.strip("()")
    cleaned = re.sub(r"(?i)(nt\$|twd|\$|元|,|\s)", "", cleaned)
    if not cleaned:
        return Decimal("0")

    try:
        amount = Decimal(cleaned)
    except InvalidOperation:
        return Decimal("0")

    if is_negative and amount > 0:
        amount = -amount
    return amount


def parse_roc_or_iso_date(value: str | None) -> str:
    """將民國年（115/12/19）或西元年日期文字統一轉為 ISO 8601 格式。"""
    text = normalize_text(value)
    if not text:
        return ""

    match = re.match(
        r"^(\d{3,4})[/-](\d{1,2})[/-](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$",
        text,
    )
    if match:
        year = int(match.group(1))
        if year < 1911:
            year += 1911
        month = int(match.group(2))
        day = int(match.group(3))
        if match.group(4) is not None:
            hour = int(match.group(4))
            minute = int(match.group(5))
            second = int(match.group(6) or 0)
            return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}"
        return f"{year:04d}-{month:02d}-{day:02d}"

    compact = re.match(r"^(\d{4})(\d{2})(\d{2})$", text)
    if compact:
        return f"{compact.group(1)}-{compact.group(2)}-{compact.group(3)}"

    return text


# 依 2025–2026 Moneybook 明細（10,553 筆，其中帳戶互轉 4,792 筆）整理之各銀行轉帳明細正規表達式。
# 用於萃取 (對方銀行代碼, 對方帳號, 來源規則名稱)，再搭配本人帳號清單／投資／繳費紀錄驗證互轉。
OWN_TRANSFER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("土銀_跨行", re.compile(r"(?:跨行轉帳|網路跨行|行動跨行)\s*-\s*(?P<bank>\d{3})-(?P<acct>\d{10,16})")),
    ("郵局_跨轉", re.compile(r"(?:門號跨轉|網路跨行|預網跨轉|跨行轉入|跨行轉出|網路轉帳)\s*-\s*(?P<acct>\d{10,16})")),
    ("郵局_電支儲值", re.compile(r"(?:一卡通|愛金卡|悠遊付|全盈支付|全支付)\s*-\s*(?:儲值\s*)?(?P<acct>\d{10,16})")),
    ("一銀_轉帳", re.compile(r"(?:網路跨行轉帳|晶片金融卡轉帳存入|晶片金融卡轉帳支出|晶片卡轉帳存入|整批扣款)\s*-\s*(?:.*?\s)?(?P<acct>\d{16,20})")),
    ("兆豐_轉帳", re.compile(r"(?:轉帳|網際轉)\s*-\s*(?P<bank>\d{3})-(?P<acct>\d{10,16})")),
    ("華南_轉帳", re.compile(r"(?:atm轉|網路轉)\s*-\s*(?P<acct>\d{16,20})", re.IGNORECASE)),
    ("國泰_跨入轉出", re.compile(r"(?:跨行轉入|電子轉出)\s*-\s*(?:.*?\s)?\((?P<bank>\d{3})\)(?P<acct>[\d\*]{10,16})")),
    ("新光_跨轉", re.compile(r"(?:mb跨轉|at跨收|網銀跨支|行動跨支)\s*-\s*.*?(?P<acct>\d{16})", re.IGNORECASE)),
    ("玉山_跨轉", re.compile(r"(?:atm跨行轉|atm跨轉優|行銀跨行轉優|行銀跨行轉帳|網路跨行轉帳|連結帳戶交易)\s*-\s*.*?(?P<bank>\d{3})[/-](?P<acct>\d{16})", re.IGNORECASE)),
    ("上海商銀_跨轉_前置", re.compile(r"(?P<bank>\d{3})[^\d-]*-(?P<acct>\d{7,16})\s*-\s*(?:網路跨轉|atm\s*轉帳)", re.IGNORECASE)),
    ("上海商銀_跨轉_後置", re.compile(r"(?:網路跨轉|atm\s*轉帳)\s*-\s*(?P<bank>\d{3})[^\d-]*-(?P<acct>\d{7,16})", re.IGNORECASE)),
    ("永豐_轉帳", re.compile(r"(?:atm轉帳|跨行轉帳|手機轉帳)\s*-\s*(?P<acct>\d{16,19})", re.IGNORECASE)),
    ("中信_跨轉", re.compile(r"跨行轉\s*-\s*(?:行動網|[\u4e00-\u9fff\s]+)\s*(?P<acct>[\d\*]{10,16})")),
    ("元大_轉出", re.compile(r"(?:行動轉出|atm轉|網銀轉出)\s*-\s*(?P<acct>\d{16})(?:\s+(?P<bank>\d{3}))?", re.IGNORECASE)),
    ("台新_cd轉", re.compile(r"cd轉(?:出|入)\s*-\s*(?:atm|網路跨行)\s*(?P<bank>\d{3})-(?P<acct>\d{16})", re.IGNORECASE)),
    ("富邦_跨轉", re.compile(r"(?:行動跨轉|網路跨轉|門號跨轉)\s*-\s*(?P<acct>\d{16})?.*?營業部|cd轉收\s*-\s*(?P<masked>\*{4,}\d+)", re.IGNORECASE)),
    ("王道_轉帳", re.compile(r"(?:第一銀行|臺灣銀行|國泰世華|台新銀行|中國信託|土地銀行|中華郵政|永豐銀行|台北富邦|兆豐銀行|華南銀行|玉山銀行|上海銀行|上海商銀|新光銀行|連線銀行|將來銀行|元大銀行|合作金庫)\s+(?P<acct>[\d\*]{10,16}).*-\s*(?:轉入|轉出)")),
    ("將來_轉帳", re.compile(r"(?:轉出\s*-\s*轉出至.+?\(.+?(?P<bank>\d{3})-(?P<acct>\d{16})\)|(?:轉入|atm轉出)\s*-\s*.+?-(?P<acct2>\d{10,16}))", re.IGNORECASE)),
    ("電子票證_自動儲值", re.compile(r"(?:自動儲值|儲值\(自動儲值\))\s*-\s*(?:中華郵政|台灣銀行|臺灣銀行|第一銀行|土地銀行|王道銀行)")),
)


def extract_transfer_counterparty(description: str) -> dict[str, str] | None:
    """從各銀行轉帳明細文字萃取對方銀行代碼與帳號（含遮罩，供配對佐證用）。"""
    text = normalize_text(description)
    if not text:
        return None
    for rule_name, pattern in OWN_TRANSFER_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        gd = m.groupdict()
        acct = gd.get("acct") or gd.get("acct2") or gd.get("masked") or ""
        bank = gd.get("bank") or ""
        return {
            "rule": rule_name,
            "bank_code": bank,
            "account_no": acct,
            "masked_account": mask_card_no(acct) if acct else "",
        }
    return None


def _normalize_account_digits(account_no: str) -> str:
    """移除非數字字元並去除前導 0，便於跨行比對（例如 0000123456 vs 123456）。"""
    digits = re.sub(r"\D", "", account_no or "")
    return digits.lstrip("0") or digits


def match_own_account(
    counterparty_account: str,
    known_own_accounts: set[str] | frozenset[str] | None,
) -> bool:
    """嚴格依據帳號比對是否屬於本人自有帳號（支援含 * 遮罩帳號之尾碼比對）。

    規則：
    - 未遮罩帳號：去除非數字與前導 0 後完全相符才算命中。
    - 遮罩帳號（如 `***********56789` 或 `1234***5678`）：至少需有 4 位連續尾碼，
      且前綴（若有）與尾碼皆須相符才算命中。
    """
    raw = (counterparty_account or "").strip()
    if not raw or not known_own_accounts:
        return False

    normalized_known = [
        _normalize_account_digits(a) for a in known_own_accounts if re.sub(r"\D", "", a or "")
    ]
    if not normalized_known:
        return False

    if "*" in raw:
        parts = [re.sub(r"\D", "", p) for p in re.split(r"\*+", raw)]
        prefix = parts[0].lstrip("0") if parts else ""
        suffix = parts[-1] if len(parts) > 1 else ""
        if len(suffix) < 4:
            return False
        for known in normalized_known:
            if known.endswith(suffix) and (not prefix or known.startswith(prefix)):
                return True
        return False

    candidate = _normalize_account_digits(raw)
    return bool(candidate) and candidate in normalized_known


def has_internal_transfer_evidence(
    counterparty_account: str = "",
    known_own_accounts: set[str] | frozenset[str] | None = None,
    has_investment_match: bool = False,
    has_bill_payment_match: bool = False,
    matched_own_account: bool = False,
) -> bool:
    """判斷是否有足夠佐證可認定為帳戶互轉。

    僅憑交易類別或關鍵字不可斷定為內部移轉，必須符合下列至少一項：
    1. 轉出／轉入帳號與本人其他已登記帳戶配對成功 (`matched_own_account` 或帳號命中 `known_own_accounts`)
    2. 搭配投資交割／贖回紀錄配對成功 (`has_investment_match`)
    3. 搭配信用卡繳費／電子票證加值入帳紀錄配對成功 (`has_bill_payment_match`)
    """
    if matched_own_account or has_investment_match or has_bill_payment_match:
        return True
    return match_own_account(counterparty_account, known_own_accounts)


def classify_transaction(
    description: str,
    amount: Decimal,
    tx_type: str = "",
    rules: tuple[CategoryRule, ...] | list[CategoryRule] = MERCHANT_RULES,
    transfer_evidence: bool = False,
    counterparty_account: str = "",
    known_own_accounts: set[str] | frozenset[str] | None = None,
    has_investment_match: bool = False,
    has_bill_payment_match: bool = False,
) -> tuple[str, bool]:
    """依關鍵字與帳號佐證自動分類，回傳 (分類名稱, 是否為已佐證之內部移轉)。

    重要原則：
    - 「帳戶互轉」不可僅憑交易類別或關鍵字（如「跨行轉帳」「門號轉帳」）認定，
      因為轉帳對象可能是他人；必須搭配本人帳號比對成功（或投資／繳費配對佐證）。
    - 非轉帳規則（例如備註含宿舍電費、獎學金、餐飲商家）會優先於一般轉帳關鍵字比對，
      避免轉給他人的消費或繳費被誤歸為帳戶互轉。
    """
    from core.categories import ALWAYS_NON_EXPENSE_CATEGORIES, CAT_INTERNAL_TRANSFER

    haystack = normalize_text(f"{tx_type} {description}").upper()
    extracted = extract_transfer_counterparty(f"{tx_type} {description}")
    effective_acct = counterparty_account or (extracted["account_no"] if extracted else "")
    verified_transfer = transfer_evidence or has_internal_transfer_evidence(
        counterparty_account=effective_acct,
        known_own_accounts=known_own_accounts,
        has_investment_match=has_investment_match,
        has_bill_payment_match=has_bill_payment_match,
    )

    # 若帳號明確命中本人自有帳戶，直接認定為帳戶互轉
    if verified_transfer and match_own_account(effective_acct, known_own_accounts):
        return CAT_INTERNAL_TRANSFER, True

    for rule in sorted(rules, key=lambda r: r.priority):
        if rule.keyword.upper() not in haystack:
            continue
        abs_amount = abs(amount)
        if rule.min_amount is not None and abs_amount < rule.min_amount:
            continue
        if rule.max_amount is not None and abs_amount > rule.max_amount:
            continue
        if rule.category in ALWAYS_NON_EXPENSE_CATEGORIES:
            return rule.category, True
        # 關鍵字命中 CAT_INTERNAL_TRANSFER 時，若無帳號/投資/繳費佐證，不可斷定為帳戶互轉，繼續往下比對
        if rule.category == CAT_INTERNAL_TRANSFER:
            if verified_transfer:
                return rule.category, True
            continue
        if rule.category in INTERNAL_TRANSFER_CATEGORIES:
            return rule.category, verified_transfer
        return rule.category, False

    if "加值" in haystack:
        return CAT_ETICKET_TOPUP, verified_transfer
    if "退貨" in haystack or "退款" in haystack:
        return CAT_REFUND, False
    return CAT_UNCATEGORIZED, False


def compute_dedup_hash(
    account_key: str,
    tx_datetime: str,
    amount: Decimal,
    description: str,
    balance_after: Decimal | None = None,
    occurrence_index: int = 0,
) -> str:
    """產生交易去重用 SHA-256 雜湊。"""
    balance_str = "" if balance_after is None else str(balance_after.normalize())
    payload = "|".join(
        [
            normalize_text(account_key),
            normalize_text(tx_datetime),
            str(amount.normalize()),
            normalize_text(description).upper(),
            balance_str,
            str(occurrence_index),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
