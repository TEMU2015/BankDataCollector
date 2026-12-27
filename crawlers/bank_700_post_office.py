"""中華郵政（700）網路郵局半自動唯讀同步爬蟲。

設計原則：
1. 純帳務唯讀：僅登入並操作「資產總覽」→「交易明細查詢」，絕不執行轉帳、約定、密碼變更等任何異動操作。
2. 沿用專案既有 Selenium + `CaptchaDialog`：自動填寫身分證號、使用者代號與網路密碼後，
   擷取頁面驗證碼圖片彈出視窗由使用者人工確認（或切換為瀏覽器手動完成登入）。
3. 零機密外洩：不寫死、不記錄、不印出任何身分證號、使用者代號、密碼、完整帳號、IP 或個人附言；
   寫入資料庫的帳號固定遮罩為 `****{末四碼}`。
4. 支援多存簿帳號與 `續上一筆`／`續上一行` 續列合併。
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import re
import tempfile
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from core.categories import CAT_UNCATEGORIZED
from core.db import (
    DEFAULT_DB_PATH,
    compute_account_key_hash,
    ensure_bank_account,
    get_connection,
    init_db,
    insert_bank_transactions,
    log_sync,
    update_sync_log,
)
from core.institutions import get_institution
from core.normalizer import classify_transaction
from crawlers.captcha_dialog import prompt_captcha_code

LOGIN_URL = "https://ipost.post.gov.tw/pst/home.html"
INST_CODE = "700"
_INST_DEF = get_institution(INST_CODE)
INST_NAME = _INST_DEF.name if _INST_DEF else "中華郵政"

_CONTINUATION_SUMMARIES = {"續上一筆", "續上一行"}
_EPAY_SUMMARIES = {"愛金卡", "一卡通", "悠遊付", "全盈支付"}
_ROC_DATE_RE = re.compile(r"(\d{2,3})/(\d{1,2})/(\d{1,2})")
_TIME_RE = re.compile(r"(\d{1,2}:\d{2}:\d{2})")
_MACHINE_CODE_RE = re.compile(r"^([A-Za-z0-9]{3})([A-Za-z0-9]{3})-([A-Za-z0-9]+)$")
_MACHINE_CODE_DASHED_RE = re.compile(r"^([A-Za-z0-9]{2,4})-([A-Za-z0-9]{2,4})-([A-Za-z0-9]+)$")
_BANK_CODE_NAME_RE = re.compile(r"^([A-Za-z0-9]{3})\s*([^\d\sA-Za-z\-]+.*)$")
_ACCOUNT_TOKEN_RE = re.compile(r"^(?:GR-[A-Za-z0-9]+|OF-[A-Za-z0-9]+|[\d\*]{10,20})$", re.IGNORECASE)
_MIXED_ACCT_NAME_RE = re.compile(r"^((?:GR-|OF-)?[\d\*]{10,20})\s+(.+)$", re.IGNORECASE)
_POSTAL_PAYMENT_RE = re.compile(r"^(\d{6})(.+)$")
_OF_BRANCH_RE = re.compile(r"^OF-(\d{6})$", re.IGNORECASE)
_EPAY_SEQ_RE = re.compile(r"^\d{10,20}$")


def mask_account_no(account_no: str) -> str:
    """遮罩自有郵局帳號（僅供 accounts.masked_no 顯示），保留末五碼。"""
    digits = re.sub(r"\D", "", str(account_no or ""))
    if len(digits) >= 5:
        return f"****{digits[-5:]}"
    if digits:
        return f"****{digits}"
    return "****"


def _to_halfwidth_ascii(text: str) -> str:
    """將全形英數與常用標點符號轉為半形（保留中文字元）。"""
    out: list[str] = []
    for ch in str(text or ""):
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"[\s\u3000]+", " ", str(text or "")).strip()


def _strip_all_whitespace(text: str) -> str:
    return re.sub(r"[\s\u3000]+", "", str(text or "")).strip()


def _compact_summary(text: str) -> str:
    return _strip_all_whitespace(text)


def _split_lines(text: str) -> list[str]:
    parts: list[str] = []
    for line in str(text or "").splitlines():
        cleaned = _normalize_whitespace(line)
        if cleaned:
            parts.append(cleaned)
    return parts


def parse_machine_code(token: str) -> tuple[str, str, str] | None:
    """解析 `012012-6804011` 或 `004-700-TBMT34D8` 格式（皆可能含英文）。

    回傳 `(來源或轉入帳戶銀行別, 機器行, 機器號碼)`，不符格式回傳 None。
    """
    cleaned = _strip_all_whitespace(_to_halfwidth_ascii(token))
    m = _MACHINE_CODE_RE.match(cleaned) or _MACHINE_CODE_DASHED_RE.match(cleaned)
    if not m:
        return None
    return m.group(1).upper(), m.group(2).upper(), m.group(3).upper()


def _parse_amount(text: str) -> Decimal:
    cleaned = re.sub(r"[^\d.\-]", "", str(text or "").strip())
    if not cleaned:
        return Decimal("0")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return Decimal("0")


def _parse_optional_amount(text: str) -> Decimal | None:
    cleaned = re.sub(r"[^\d.\-]", "", str(text or "").strip())
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def parse_roc_datetime(cell_text: str) -> tuple[str, str]:
    """將民國日期時間字串（例：'115/12/21\\n03:18:14'）轉為 (ISO 日期, ISO 日期時間)。"""
    raw = str(cell_text or "").strip()
    date_match = _ROC_DATE_RE.search(raw)
    if not date_match:
        return "", raw
    roc_year, month, day = (int(x) for x in date_match.groups())
    greg_year = roc_year + 1911
    iso_date = f"{greg_year:04d}-{month:02d}-{day:02d}"
    time_match = _TIME_RE.search(raw)
    if time_match:
        hh, mm, ss = (int(x) for x in time_match.group(1).split(":"))
        return iso_date, f"{iso_date} {hh:02d}:{mm:02d}:{ss:02d}"
    return iso_date, iso_date


def _join_continuation_no_space(existing: str, addition: str) -> str:
    """合併續行文字時移除空白，不加任何『合併：』前綴。"""
    a = _strip_all_whitespace(existing)
    b = _strip_all_whitespace(addition)
    if not b:
        return a
    if not a:
        return b
    if b in a:
        return a
    return f"{a}{b}"


def _is_continuation_row(summary: str) -> bool:
    return _compact_summary(summary) in _CONTINUATION_SUMMARIES


def _is_fee_row(summary: str) -> bool:
    return _compact_summary(summary) == "手續費"


def _build_dedup_hash(
    account_id: int,
    tx_datetime: str,
    summary: str,
    withdrawal: str,
    deposit: str,
    balance_after: str | None,
    counterparty_account: str,
    remark: str,
    memo: str,
    occurrence: int,
) -> str:
    """僅以原始交易內容計算雜湊（帳戶同一性已先於外層以機構＋帳號全碼雜湊確認）。"""
    _ = account_id
    payload = "|".join(
        [
            tx_datetime,
            _compact_summary(summary),
            withdrawal,
            deposit,
            "" if balance_after is None else balance_after,
            counterparty_account,
            remark,
            memo,
            str(occurrence),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_fee_meta(remark_lines: list[str]) -> dict[str, str]:
    """從手續費列的備註擷取機器碼、對方銀行名稱與非機器碼備註（如電支消費、DEPST）。"""
    machine_peer_bank = ""
    machine_bank_code = ""
    machine_id = ""
    bank_code = ""
    bank_name = ""
    fee_remarks: list[str] = []
    for line in remark_lines:
        half = _normalize_whitespace(_to_halfwidth_ascii(line))
        compact = _strip_all_whitespace(half)
        if not compact:
            continue
        parsed_machine = parse_machine_code(compact)
        if parsed_machine:
            p_bank, m_bank, m_id = parsed_machine
            machine_peer_bank = p_bank
            machine_bank_code = m_bank
            machine_id = m_id
            if not bank_code:
                bank_code = p_bank
            continue
        if not bank_name and not re.fullmatch(r"[\dA-Za-z\-]+", compact):
            bank_name = compact
            fee_remarks.append(compact)
        else:
            fee_remarks.append(compact)
    return {
        "machine_peer_bank": machine_peer_bank,
        "machine_bank_code": machine_bank_code,
        "machine_id": machine_id,
        "bank_code": bank_code,
        "bank_name": bank_name,
        "fee_remark": "".join(fee_remarks),
    }


def _extract_structured_remark(
    summary: str,
    remark_lines: list[str],
    memo_lines: list[str],
) -> dict[str, str]:
    """從主列與續列的備註／附言分離出帳號、局號、交易序號、銀行別、戶名、機器行與機器號碼。"""
    peer_bank_code = ""
    peer_bank_name = ""
    peer_account = ""
    peer_name = ""
    branch_code = ""
    tx_seq = ""
    machine_bank_code = ""
    machine_id = ""
    clean_remarks: list[str] = []
    clean_memos: list[str] = []

    is_epay = summary in _EPAY_SUMMARIES
    is_postal = summary == "郵務支付"

    for line in remark_lines:
        half = _normalize_whitespace(_to_halfwidth_ascii(line))
        compact = _strip_all_whitespace(half)
        if not compact:
            continue

        # 郵務支付：`003107票品` -> 前 6 碼寫入郵局局號（不放對方帳號），後面文字放備註
        if is_postal and not branch_code:
            m_post = _POSTAL_PAYMENT_RE.match(compact)
            if m_post:
                branch_code = m_post.group(1)
                tail = _strip_all_whitespace(m_post.group(2))
                if tail:
                    clean_remarks.append(tail)
                continue

        # 電支（愛金卡／一卡通／悠遊付／全盈支付）：長數字串為交易序號，非對方帳號
        if is_epay and not tx_seq and _EPAY_SEQ_RE.match(compact):
            tx_seq = compact
            continue

        # 混合帳號＋戶名（例：`0101*****72115       李＊霆`）
        m_mixed = _MIXED_ACCT_NAME_RE.match(half)
        if m_mixed and not peer_account:
            peer_account = m_mixed.group(1)
            peer_name = _strip_all_whitespace(m_mixed.group(2))
            m_of = _OF_BRANCH_RE.match(peer_account)
            if m_of and not branch_code:
                branch_code = m_of.group(1)
            continue

        parsed_machine = parse_machine_code(compact)
        if parsed_machine:
            p_bank, m_bank, m_id = parsed_machine
            if not peer_bank_code:
                peer_bank_code = p_bank
            machine_bank_code = m_bank
            machine_id = m_id
            continue

        if _ACCOUNT_TOKEN_RE.match(compact) and not peer_account:
            # 除原始打碼外均不額外打碼
            peer_account = compact
            m_of = _OF_BRANCH_RE.match(peer_account)
            if m_of and not branch_code:
                branch_code = m_of.group(1)
            continue

        m_bank = _BANK_CODE_NAME_RE.match(half)
        if m_bank and not peer_bank_name:
            peer_bank_code = peer_bank_code or m_bank.group(1).upper()
            peer_bank_name = _strip_all_whitespace(m_bank.group(2))
            continue

        clean_remarks.append(compact)

    for line in memo_lines:
        compact = _strip_all_whitespace(_to_halfwidth_ascii(line))
        if compact:
            clean_memos.append(compact)

    # 若對方帳號為劃撥 GR- 且有一行簡短備註（如「成功大學」）或含打碼戶名（「王＊一」），作為原始戶名
    if peer_account.upper().startswith("GR-") and clean_remarks and not peer_name:
        peer_name = clean_remarks.pop(0)
    elif "*" in peer_account and clean_remarks and not peer_name:
        peer_name = clean_remarks.pop(0)

    return {
        "counterparty_bank_code": peer_bank_code,
        "counterparty_bank_name": peer_bank_name,
        "counterparty_account": peer_account,
        "counterparty_name": peer_name,
        "branch_code": branch_code,
        "tx_seq": tx_seq,
        "machine_bank_code": machine_bank_code,
        "machine_id": machine_id,
        "remark": "".join(clean_remarks),
        "memo": "".join(clean_memos),
    }


def parse_post_office_rows(
    raw_rows: list[list[str]],
    account_id: int,
    *,
    sort_order: str = "DESC",
) -> tuple[list[dict[str, Any]], Decimal | None]:
    """解析網路郵局 8 欄交易明細：
    - 移除摘要全形空白
    - 合併『續上一筆／續上一行』時移除空白且不加文字前綴
    - 保留原始帳號不額外打碼（僅維持銀行原始打碼）
    - 解析 `012012-6804011` 為 (來源／轉入帳戶銀行別, 機器行, 機器號碼)
    - 將同秒『手續費』列關聯回主交易，並移除獨立 0 元手續費列
    """
    is_desc = sort_order.upper() == "DESC"
    records: list[dict[str, Any]] = []
    pending_continuations: list[tuple[list[str], list[str], list[str]]] = []
    pending_fee_rows: dict[str, list[dict[str, Any]]] = {}

    for cols in raw_rows:
        if len(cols) < 8:
            continue
        dt_raw, summary_raw, reversal_raw, w_raw, d_raw, bal_raw, remark_raw, memo_raw = cols[:8]
        summary_clean = _compact_summary(summary_raw)
        if not summary_clean and not str(dt_raw or "").strip():
            continue

        # 表頭保護
        if "交易日期" in str(dt_raw) and "摘要" in summary_clean:
            continue

        remark_lines = _split_lines(remark_raw)
        memo_lines = _split_lines(memo_raw)
        raw_cols = [_normalize_whitespace(c) for c in cols[:8]]

        if _is_continuation_row(summary_clean):
            if is_desc:
                pending_continuations.append((remark_lines, memo_lines, raw_cols))
            elif records:
                prev = records[-1]
                prev["remark_lines"].extend(remark_lines)
                prev["memo_lines"].extend(memo_lines)
                prev["raw_lines"].append(raw_cols)
            continue

        tx_date, tx_datetime = parse_roc_datetime(dt_raw)
        withdrawal = _parse_amount(w_raw)
        deposit = _parse_amount(d_raw)
        amount = deposit - withdrawal
        balance_after = _parse_optional_amount(bal_raw)

        merged_raw_lines = [raw_cols]
        if pending_continuations:
            for p_rem_lines, p_memo_lines, p_raw in reversed(pending_continuations):
                remark_lines.extend(p_rem_lines)
                memo_lines.extend(p_memo_lines)
                merged_raw_lines.append(p_raw)
            pending_continuations.clear()

        if _is_fee_row(summary_clean):
            fee_meta = _parse_fee_meta(remark_lines)
            fee_info = {
                "tx_datetime": tx_datetime,
                "fee": str(withdrawal if withdrawal > 0 else Decimal("0")),
                "machine_peer_bank": fee_meta["machine_peer_bank"],
                "machine_bank_code": fee_meta["machine_bank_code"],
                "machine_id": fee_meta["machine_id"],
                "bank_code": fee_meta["bank_code"],
                "bank_name": fee_meta["bank_name"],
                "fee_remark": fee_meta["fee_remark"],
                "raw_lines": merged_raw_lines,
                "balance_after": None if balance_after is None else str(balance_after),
            }
            if is_desc:
                pending_fee_rows.setdefault(tx_datetime, []).append(fee_info)
            elif records and records[-1]["tx_datetime"] == tx_datetime:
                target = records[-1]
                target["fee_info"] = fee_info
                target["raw_lines"].extend(merged_raw_lines)
            elif Decimal(fee_info["fee"]) > 0:
                records.append(
                    {
                        "tx_date": tx_date,
                        "tx_datetime": tx_datetime,
                        "summary": summary_clean,
                        "reversal_mark": _normalize_whitespace(reversal_raw),
                        "withdrawal": str(withdrawal),
                        "deposit": str(deposit),
                        "amount": str(amount),
                        "balance_after": None if balance_after is None else str(balance_after),
                        "remark_lines": remark_lines,
                        "memo_lines": memo_lines,
                        "raw_lines": merged_raw_lines,
                        "fee_info": fee_info,
                    }
                )
            continue

        fee_info = None
        if tx_datetime in pending_fee_rows and pending_fee_rows[tx_datetime]:
            fee_info = pending_fee_rows[tx_datetime].pop(0)
            merged_raw_lines.extend(fee_info["raw_lines"])

        records.append(
            {
                "tx_date": tx_date,
                "tx_datetime": tx_datetime,
                "summary": summary_clean,
                "reversal_mark": _normalize_whitespace(reversal_raw),
                "withdrawal": str(withdrawal),
                "deposit": str(deposit),
                "amount": str(amount),
                "balance_after": None if balance_after is None else str(balance_after),
                "remark_lines": remark_lines,
                "memo_lines": memo_lines,
                "raw_lines": merged_raw_lines,
                "fee_info": fee_info,
            }
        )

    # 若有任何非 0 元且未配對的手續費列，保留為獨立紀錄（0 元則略過）
    for dt_key, leftovers in pending_fee_rows.items():
        for fee_info in leftovers:
            fee_amt = Decimal(fee_info["fee"])
            if fee_amt > 0:
                records.append(
                    {
                        "tx_date": dt_key[:10],
                        "tx_datetime": dt_key,
                        "summary": "手續費",
                        "reversal_mark": "",
                        "withdrawal": str(fee_amt),
                        "deposit": "0",
                        "amount": str(-fee_amt),
                        "balance_after": fee_info["balance_after"],
                        "remark_lines": [fee_info["fee_remark"] or fee_info["bank_name"]],
                        "memo_lines": [],
                        "raw_lines": fee_info["raw_lines"],
                        "fee_info": fee_info,
                    }
                )

    # 計算最新結存金額
    latest_balance: Decimal | None = None
    ordered_for_balance = records if is_desc else list(reversed(records))
    for rec in ordered_for_balance:
        if rec["balance_after"] is not None:
            latest_balance = Decimal(rec["balance_after"])
            break

    # 結構化欄位 + 分類 + 冪等 dedup_hash
    seen_counts: dict[str, int] = {}
    output: list[dict[str, Any]] = []
    for rec in records:
        parsed_meta = _extract_structured_remark(rec["summary"], rec["remark_lines"], rec["memo_lines"])
        fee_info = rec.get("fee_info")
        if fee_info:
            if fee_info.get("bank_code") and not parsed_meta["counterparty_bank_code"]:
                parsed_meta["counterparty_bank_code"] = fee_info["bank_code"]
            if fee_info.get("bank_name") and not parsed_meta["counterparty_bank_name"]:
                parsed_meta["counterparty_bank_name"] = fee_info["bank_name"]
            if fee_info.get("machine_bank_code") and not parsed_meta["machine_bank_code"]:
                parsed_meta["machine_bank_code"] = fee_info["machine_bank_code"]
            if fee_info.get("machine_id") and not parsed_meta["machine_id"]:
                parsed_meta["machine_id"] = fee_info["machine_id"]
            if rec["summary"] in _EPAY_SUMMARIES and fee_info.get("fee_remark"):
                # 電支手續費備註（電支消費／電支儲值／電支轉入／DEPST）移至主備註，DEPST 維持原文
                fee_rem = str(fee_info["fee_remark"])
                if not parsed_meta["remark"]:
                    parsed_meta["remark"] = fee_rem
                elif fee_rem not in parsed_meta["remark"]:
                    parsed_meta["remark"] = f"{parsed_meta['remark']}{fee_rem}"
            fee_val = str(fee_info.get("fee") or "0")
        else:
            fee_val = "0"

        tx_seq = str(parsed_meta.get("tx_seq") or "")

        # 僅在網路轉帳／行動轉帳且非劃撥 GR- 帳號、無銀行別時預設為 700 中華郵政
        if (
            not parsed_meta["counterparty_bank_code"]
            and rec["summary"] not in ("郵務支付", "利息", "卡片提款")
        ):
            acct_up = parsed_meta["counterparty_account"].upper()
            if (
                not acct_up.startswith("GR-")
                and rec["summary"] in ("網路轉帳", "行動轉帳")
                and acct_up
            ):
                parsed_meta["counterparty_bank_code"] = "700"
                if not parsed_meta["counterparty_bank_name"]:
                    parsed_meta["counterparty_bank_name"] = "中華郵政"

        base_key = "|".join(
            [
                str(account_id),
                rec["tx_datetime"],
                rec["summary"],
                rec["withdrawal"],
                rec["deposit"],
                "" if rec["balance_after"] is None else rec["balance_after"],
                parsed_meta["counterparty_account"],
                parsed_meta["branch_code"],
                tx_seq,
                parsed_meta["remark"],
                parsed_meta["memo"],
            ]
        )
        occ = seen_counts.get(base_key, 0)
        seen_counts[base_key] = occ + 1

        amt_dec = Decimal(rec["amount"])
        haystack = " ".join(
            [
                rec["summary"],
                parsed_meta["counterparty_bank_name"],
                parsed_meta["counterparty_name"],
                parsed_meta["remark"],
                parsed_meta["memo"],
            ]
        ).strip()
        try:
            category, _ = classify_transaction(
                haystack,
                amt_dec,
                tx_type=rec["summary"],
            )
        except Exception:
            category = CAT_UNCATEGORIZED

        if any(k in rec["summary"] for k in ("跨轉", "網路跨行", "網路轉帳", "跨行轉入", "提轉")):
            category = category if category != CAT_UNCATEGORIZED else "轉帳"

        output.append(
            {
                "tx_date": rec["tx_date"],
                "tx_datetime": rec["tx_datetime"],
                "summary": rec["summary"],
                "reversal_mark": rec["reversal_mark"],
                "withdrawal": rec["withdrawal"],
                "deposit": rec["deposit"],
                "amount": rec["amount"],
                "balance_after": rec["balance_after"],
                "remark": parsed_meta["remark"],
                "memo": parsed_meta["memo"],
                "counterparty_bank_code": parsed_meta["counterparty_bank_code"],
                "counterparty_bank_name": parsed_meta["counterparty_bank_name"],
                "counterparty_account": (
                    parsed_meta["counterparty_account"].zfill(16)
                    if re.fullmatch(r"[\d\*]+", parsed_meta["counterparty_account"])
                    and len(parsed_meta["counterparty_account"]) < 16
                    else parsed_meta["counterparty_account"]
                ),
                "counterparty_name": parsed_meta["counterparty_name"],
                "branch_code": parsed_meta["branch_code"],
                "machine_bank_code": parsed_meta["machine_bank_code"],
                "machine_id": parsed_meta["machine_id"],
                "fee": fee_val,
                "tx_seq": tx_seq,
                "category": category,
                "is_internal_transfer": False,
                "raw_json": json.dumps(rec["raw_lines"], ensure_ascii=False),
                "dedup_hash": _build_dedup_hash(
                    account_id,
                    rec["tx_datetime"],
                    rec["summary"],
                    rec["withdrawal"],
                    rec["deposit"],
                    rec["balance_after"],
                    parsed_meta["counterparty_account"],
                    parsed_meta["remark"],
                    parsed_meta["memo"],
                    occ,
                ),
            }
        )

    return output, latest_balance


class PostOfficeCrawler:
    """中華郵政網路郵局半自動唯讀同步器（Selenium）。"""

    def __init__(
        self,
        id_no: str,
        user_id: str,
        password: str,
        *,
        driver: webdriver.Chrome | None = None,
        timeout: int = 20,
        manual_login_wait_seconds: int = 180,
    ) -> None:
        self.id_no = id_no.strip().upper()
        self.user_id = user_id.strip()
        self.password = password.strip()
        self._external_driver = driver is not None
        self.driver = driver or self._create_driver()
        self.timeout = timeout
        self.manual_login_wait_seconds = manual_login_wait_seconds
        self.wait = WebDriverWait(self.driver, timeout)

    @staticmethod
    def _create_driver() -> webdriver.Chrome:
        options = webdriver.ChromeOptions()
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--start-maximized")
        return webdriver.Chrome(options=options)

    def close(self) -> None:
        if not self._external_driver:
            try:
                self.driver.quit()
            except Exception:
                pass

    def _safe_click(self, elem: Any) -> None:
        try:
            elem.click()
        except Exception:
            self.driver.execute_script("arguments[0].click();", elem)

    def _is_logged_in(self) -> bool:
        try:
            if self.driver.find_elements(By.CSS_SELECTOR, "[ng-controller='EB100103Controller']"):
                return True
            if self.driver.find_elements(By.CSS_SELECTOR, "[ng-controller='EB100200Controller']"):
                return True
            if self.driver.find_elements(By.CSS_SELECTOR, "a[ng-click*='loginOut']"):
                return True
            if self.driver.find_elements(By.CSS_SELECTOR, "li[ng-click*='loginOut']"):
                return True
        except Exception:
            return False
        return False

    def _handle_duplicate_login_notice(self) -> bool:
        try:
            logout_btns = self.driver.find_elements(By.CSS_SELECTOR, "a[ng-click*='wsLogout']")
            for btn in logout_btns:
                if btn.is_displayed():
                    print("偵測到前次未正常登出提示，正在重設登入狀態...")
                    self._safe_click(btn)
                    time.sleep(1.5)
                    return True
        except Exception:
            pass
        return False

    def _dismiss_announcement_popup(self, max_rounds: int = 3) -> bool:
        """關閉登入頁可能出現的公告彈窗（點選「確定／確認／我知道了／關閉」），避免遮擋驗證碼截圖。"""
        closed_any = False
        for _ in range(max_rounds):
            closed_this_round = False

            # 1. 原生 JavaScript alert / confirm
            try:
                alert = self.driver.switch_to.alert
                alert.accept()
                closed_any = True
                closed_this_round = True
                time.sleep(0.4)
                continue
            except Exception:
                pass

            # 2. 常見公告彈窗容器內的「確定／確認／我知道了／關閉」按鈕
            xpaths = (
                "//*[contains(@class,'modal') or contains(@class,'dialog') or contains(@class,'box') "
                "or contains(@class,'popup') or contains(@class,'alert') or @role='dialog']"
                "//*[self::a or self::button or self::input]"
                "[normalize-space(.)='確定' or normalize-space(.)='確認' "
                "or normalize-space(.)='我知道了' or normalize-space(.)='關閉' "
                "or @value='確定' or @value='確認' or @value='關閉']",
                "//*[@id='boxclose' or @id='boxclose2' or contains(@class,'boxclose')]",
                "//*[self::a or self::button or self::input]"
                "[normalize-space(.)='確定' or normalize-space(.)='我知道了' or @value='確定']",
            )
            for xp in xpaths:
                try:
                    elems = self.driver.find_elements(By.XPATH, xp)
                    for el in elems:
                        try:
                            if not el.is_displayed():
                                continue
                            self._safe_click(el)
                            closed_any = True
                            closed_this_round = True
                            time.sleep(0.5)
                            break
                        except Exception:
                            continue
                except Exception:
                    continue
                if closed_this_round:
                    break

            if not closed_this_round:
                break
        return closed_any

    def _fill_login_credentials(self) -> None:
        cif_input = self.wait.until(EC.presence_of_element_located((By.ID, "cifID")))
        uid_input = self.driver.find_element(By.ID, "userID_1_Input")
        pwd_input = self.driver.find_element(By.ID, "userPWD_1_Input")

        # 透過 AngularJS input 事件確保 ng-model 同步更新
        for elem, value in (
            (cif_input, self.id_no),
            (uid_input, self.user_id),
            (pwd_input, self.password),
        ):
            elem.clear()
            elem.send_keys(value)

    def _capture_captcha_image(self, target_path: Path) -> bool:
        try:
            self._dismiss_announcement_popup()
            img_elem = self.wait.until(
                EC.visibility_of_element_located((By.CSS_SELECTOR, "#tab1 .codes_img img"))
            )
            time.sleep(0.3)
            img_elem.screenshot(str(target_path))
            return target_path.exists() and target_path.stat().st_size > 0
        except Exception:
            return False

    def _wait_for_manual_login(self) -> bool:
        deadline = time.time() + self.manual_login_wait_seconds
        print(f"請在瀏覽器視窗中完成驗證碼輸入並登入（最多等待 {self.manual_login_wait_seconds} 秒）...")
        while time.time() < deadline:
            if self._is_logged_in():
                return True
            time.sleep(1.0)
        return False

    def login(self, max_captcha_attempts: int = 3) -> None:
        """開啟網路郵局登入頁，預填帳密並透過人工確認驗證碼完成登入。"""
        self.driver.get(LOGIN_URL)
        time.sleep(1.2)
        self._dismiss_announcement_popup()
        self._handle_duplicate_login_notice()

        # 確保停留在「身分證(ID)登入」分頁 (#tab1)
        try:
            tab1 = self.driver.find_element(By.CSS_SELECTOR, "li.tab1_txt")
            if "active" not in (tab1.get_attribute("class") or ""):
                self._safe_click(tab1)
                time.sleep(0.3)
        except NoSuchElementException:
            pass

        with tempfile.TemporaryDirectory() as tmpdir:
            captcha_path = Path(tmpdir) / "post_captcha.png"
            for attempt in range(1, max_captcha_attempts + 1):
                if self._is_logged_in():
                    return

                self._dismiss_announcement_popup()
                self._handle_duplicate_login_notice()
                self._fill_login_credentials()

                captured = self._capture_captcha_image(captcha_path)
                if not captured:
                    print("無法擷取驗證碼圖片，改為等待瀏覽器手動登入。")
                    if self._wait_for_manual_login():
                        return
                    raise RuntimeError("等待中華郵政網路郵局手動登入逾時。")

                result = prompt_captcha_code(
                    captcha_path,
                    title="中華郵政網路郵局 — 驗證碼",
                    prompt_text=f"請輸入 4 碼圖形驗證碼（第 {attempt}/{max_captcha_attempts} 次）",
                    hint_text="輸入後按 Enter 送出；點擊「改用瀏覽器手動」則直接在視窗登入",
                    allow_manual_fallback=True,
                )

                if result.status == "manual_fallback":
                    if self._wait_for_manual_login():
                        return
                    raise RuntimeError("等待中華郵政網路郵局手動登入逾時。")

                if result.status == "cancelled" or not result.code:
                    raise RuntimeError("已取消中華郵政網路郵局同步。")

                captcha_input = self.driver.find_element(By.CSS_SELECTOR, "#tab1 input[name='captcha']")
                captcha_input.clear()
                captcha_input.send_keys(result.code)

                login_btn = self.driver.find_element(By.CSS_SELECTOR, "#tab1 a[ng-click*='loginCheck']")
                self._safe_click(login_btn)

                # 等待登入完成（含 loading_t.gif 約 5-10 秒）或錯誤彈窗
                deadline = time.time() + 20
                while time.time() < deadline:
                    if self._is_logged_in():
                        self._wait_loading_done(timeout=15.0)
                        time.sleep(1.0)
                        return
                    if self._handle_duplicate_login_notice():
                        break
                    try:
                        mess = self.driver.find_element(By.ID, "mess")
                        if mess.is_displayed() and mess.text.strip():
                            err_text = mess.text.strip()
                            print(f"登入提示：{err_text}")
                            # 關閉提示框並換驗證碼重試
                            try:
                                close_btn = self.driver.find_element(By.ID, "boxclose")
                                self._safe_click(close_btn)
                            except Exception:
                                pass
                            try:
                                refresh = self.driver.find_element(By.CSS_SELECTOR, "#tab1 a.codes_replace")
                                self._safe_click(refresh)
                            except Exception:
                                pass
                            time.sleep(1.0)
                            break
                    except NoSuchElementException:
                        pass
                    time.sleep(0.5)

        if not self._is_logged_in():
            if self._wait_for_manual_login():
                return
            raise RuntimeError("中華郵政網路郵局登入未完成（為避免帳號鎖定，已停止自動重試）。")

    def _click_tx_query_link(self) -> bool:
        """嘗試點擊已展開之「交易明細查詢」連結。"""
        xpaths = (
            "//a[normalize-space()='交易明細查詢']",
            "//a[contains(normalize-space(.), '交易明細')]",
        )
        for xp in xpaths:
            links = self.driver.find_elements(By.XPATH, xp)
            for link in links:
                try:
                    txt = (link.text or "").strip()
                    if not txt:
                        continue
                    if not link.is_displayed():
                        # 嘗試 JS 點擊（部分 AngularJS 選單在動畫或 overflow 容器中被判定為不可見）
                        self.driver.execute_script("arguments[0].click();", link)
                    else:
                        self._safe_click(link)
                    self.wait.until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "[ng-controller='EB100200Controller']"))
                    )
                    time.sleep(0.8)
                    return True
                except Exception:
                    continue
        return False

    def _navigate_to_tx_query(self) -> None:
        """從資產總覽或側邊選單前往「交易明細查詢」（EB100200）。"""
        if self.driver.find_elements(By.CSS_SELECTOR, "[ng-controller='EB100200Controller']"):
            return

        # 1. 若子選單已展開，直接點擊「交易明細查詢」
        if self._click_tx_query_link():
            return

        # 2. 先展開側邊選單「帳戶查詢」（siteMapLevelCtrl），再點擊「交易明細查詢」
        parent_xpaths = (
            "//a[contains(@ng-click, 'siteMapLevelCtrl') and contains(normalize-space(.), '帳戶查詢')]",
            "//a[normalize-space()='帳戶查詢']",
            "//a[contains(normalize-space(.), '帳戶查詢')]",
        )
        clicked_parent = False
        for xp in parent_xpaths:
            parents = self.driver.find_elements(By.XPATH, xp)
            for parent in parents:
                try:
                    if parent.is_displayed():
                        self._safe_click(parent)
                    else:
                        self.driver.execute_script("arguments[0].click();", parent)
                    clicked_parent = True
                    time.sleep(1.0)
                    if self._click_tx_query_link():
                        return
                except Exception:
                    continue
            if clicked_parent:
                break

        # 3. 備援：點資產總覽「存簿」列右側的「查詢」按鈕
        dtl_btns = self.driver.find_elements(By.CSS_SELECTOR, "a[ng-click*='doPbActDtl']")
        for btn in dtl_btns:
            try:
                if btn.is_displayed():
                    self._safe_click(btn)
                else:
                    self.driver.execute_script("arguments[0].click();", btn)
                self.wait.until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, "[ng-controller='EB100200Controller']"))
                )
                time.sleep(0.8)
                return
            except Exception:
                continue

        # 診斷資訊（不含任何帳號或個資，僅列出選單關鍵字與 frame 數）
        try:
            iframes = len(self.driver.find_elements(By.TAG_NAME, "iframe"))
            menu_hints: list[str] = []
            for a in self.driver.find_elements(By.XPATH, "//a[contains(.,'查詢') or contains(.,'明細') or contains(.,'存簿')]"):
                t = (a.get_attribute("textContent") or "").strip().replace("\n", " ")
                if t and t not in menu_hints:
                    menu_hints.append(f"{t}({'vis' if a.is_displayed() else 'hid'})")
                if len(menu_hints) >= 15:
                    break
            print(f"[診斷] 展開帳戶查詢={clicked_parent} | iframe數={iframes} | 頁面候選連結={menu_hints}")
        except Exception:
            pass

        raise RuntimeError("找不到「交易明細查詢」入口，請確認網路郵局頁面已完全載入。")

    def _list_passbook_accounts(self) -> list[str]:
        """讀取 #PB_ACTNO 下拉選單內所有存簿帳號（僅保留於記憶體供查詢使用）。"""
        try:
            combo_input = self.wait.until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "#PB_ACTNO input[name='PB_ACTNO']"))
            )
            self._safe_click(combo_input)
            time.sleep(0.5)
            options = self.driver.find_elements(By.CSS_SELECTOR, "ul.ui-autocomplete li")
            values: list[str] = []
            for opt in options:
                txt = opt.text.strip()
                if txt and txt not in values:
                    values.append(txt)
            # 關閉展開的選單
            self._safe_click(combo_input)
            time.sleep(0.2)
            if values:
                return values
            current = (combo_input.get_attribute("value") or "").strip()
            return [current] if current else [""]
        except Exception:
            return [""]

    def _select_passbook_account(self, account_label: str) -> None:
        if not account_label:
            return
        combo_input = self.wait.until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#PB_ACTNO input[name='PB_ACTNO']"))
        )
        current = (combo_input.get_attribute("value") or "").strip()
        if current == account_label:
            return
        self._safe_click(combo_input)
        time.sleep(0.4)
        options = self.driver.find_elements(By.CSS_SELECTOR, "ul.ui-autocomplete li")
        for opt in options:
            if opt.text.strip() == account_label:
                self._safe_click(opt)
                time.sleep(0.4)
                return

    def _run_six_month_query(self) -> None:
        """選擇「區間查詢 → 六個月 → 由新至舊」並送出查詢。"""
        rd_range = self.wait.until(EC.presence_of_element_located((By.ID, "RD_TXN_1")))
        self._safe_click(rd_range)
        time.sleep(0.3)

        rd_6m = self.wait.until(EC.presence_of_element_located((By.ID, "dateType_5")))
        self._safe_click(rd_6m)
        time.sleep(0.2)

        try:
            rd_desc = self.driver.find_element(By.ID, "RD_ORDER_2")
            self._safe_click(rd_desc)
        except NoSuchElementException:
            pass

        submit_btn = self.wait.until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "a.css_btn_class[ng-click*='doSubmit']"))
        )
        self._safe_click(submit_btn)

        # 等待 loading_t.gif 消失（通常約 5-10 秒）
        self._wait_loading_done(timeout=25.0)

        # 等待結果頁 #resultPage 與明細列 ng-repeat 出現
        self.wait.until(EC.presence_of_element_located((By.ID, "resultPage")))
        deadline = time.time() + 20.0
        while time.time() < deadline:
            self._wait_loading_done(timeout=5.0)
            try:
                rows_now = self._extract_table_rows(log_diag=False)
                if rows_now:
                    return
                page_txt = self.driver.find_element(By.ID, "resultPage").text or ""
                if any(k in page_txt for k in ("查無", "無符合", "無交易")):
                    return
            except Exception:
                pass
            time.sleep(0.5)

    def _wait_loading_done(self, timeout: float = 25.0) -> None:
        """等待網路郵局 loading_t.gif 載入動畫消失。"""
        time.sleep(0.4)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                imgs = self.driver.find_elements(By.CSS_SELECTOR, "img[src*='loading_t.gif']")
                visible = any(img.is_displayed() for img in imgs)
                if not visible:
                    return
            except StaleElementReferenceException:
                return
            except Exception:
                return
            time.sleep(0.4)

    def _show_all_rows(self) -> None:
        """將分頁下拉選單切換為「全部」，避免只抓到前 50 筆。"""
        try:
            sel_elem = self.driver.find_element(By.CSS_SELECTOR, "#pagination_bl select")
            select = Select(sel_elem)
            for opt in select.options:
                if "全部" in (opt.text or ""):
                    select.select_by_visible_text(opt.text)
                    self._wait_loading_done(timeout=15.0)
                    time.sleep(0.6)
                    return
        except (NoSuchElementException, StaleElementReferenceException):
            pass
        except Exception:
            pass

    def _extract_result_account_no(self, fallback: str) -> str:
        try:
            rows = self.driver.find_elements(By.CSS_SELECTOR, "#resultPage #css_table2 .css_tr")
            if rows:
                cells = rows[0].find_elements(By.CSS_SELECTOR, ".css_td")
                if len(cells) >= 2 and "存簿帳號" in cells[0].text:
                    txt = cells[1].text.strip()
                    if txt:
                        return txt
        except Exception:
            pass
        return fallback

    def _cell_text_with_breaks(self, elem: Any) -> str:
        """保留 <br> 換行，避免交易日期／時間或備註兩行黏在一起。"""
        txt = (elem.text or "").strip()
        if txt:
            return txt
        try:
            raw = self.driver.execute_script(
                "return (arguments[0].innerText || arguments[0].textContent || '');", elem
            )
            return str(raw or "").strip()
        except Exception:
            return (elem.get_attribute("textContent") or "").strip()

    def _extract_table_rows(self, log_diag: bool = True) -> list[list[str]]:
        """擷取結果頁 8 欄交易明細列（排除表頭與上方的帳號／期間資訊表）。"""
        raw_rows: list[list[str]] = []
        # 1. 優先精準匹配 ng-repeat 交易明細列
        repeat_rows = self.driver.find_elements(
            By.CSS_SELECTOR, "#css_table2 .css_tr[ng-repeat*='resultList']"
        )
        for tr in repeat_rows:
            cells = tr.find_elements(By.CSS_SELECTOR, ".css_td")
            if len(cells) < 8:
                continue
            vals = [self._cell_text_with_breaks(c) for c in cells[:8]]
            if any(vals):
                raw_rows.append(vals)

        # 2. 備援：掃描 #resultPage 下所有 #css_table2（排除 .title 表頭）
        css_tables = self.driver.find_elements(By.CSS_SELECTOR, "#resultPage #css_table2")
        if not raw_rows:
            for tbl in css_tables:
                for tr in tbl.find_elements(By.CSS_SELECTOR, ".css_tr"):
                    cells = tr.find_elements(By.CSS_SELECTOR, ".css_td")
                    if len(cells) < 8:
                        continue
                    if "title" in (cells[0].get_attribute("class") or ""):
                        continue
                    vals = [self._cell_text_with_breaks(c) for c in cells[:8]]
                    if any(vals):
                        raw_rows.append(vals)

        # 3. 備援：掃描 #resultPage 內所有 <table> 的 <tr>
        if not raw_rows:
            html_tables = self.driver.find_elements(By.CSS_SELECTOR, "#resultPage table")
            for tbl in html_tables:
                for tr in tbl.find_elements(By.TAG_NAME, "tr"):
                    cells = tr.find_elements(By.TAG_NAME, "td")
                    if len(cells) < 8:
                        continue
                    vals = [self._cell_text_with_breaks(c) for c in cells[:8]]
                    if any(vals):
                        raw_rows.append(vals)

        if not raw_rows and log_diag:
            try:
                rp_els = self.driver.find_elements(By.ID, "resultPage")
                rp_vis = rp_els[0].is_displayed() if rp_els else False
                css_info = [
                    len(t.find_elements(By.CSS_SELECTOR, ".css_tr"))
                    for t in css_tables
                ]
                css_cell_counts = sorted({
                    len(tr.find_elements(By.CSS_SELECTOR, ".css_td"))
                    for t in css_tables
                    for tr in t.find_elements(By.CSS_SELECTOR, ".css_tr")
                })
                html_tbl_info = [
                    len(t.find_elements(By.TAG_NAME, "tr"))
                    for t in self.driver.find_elements(By.CSS_SELECTOR, "#resultPage table")
                ]
                print(
                    f"[診斷] #resultPage 可見={rp_vis} | "
                    f"#css_table2 數量={len(css_tables)} 列數={css_info} 欄數={css_cell_counts} | "
                    f"table 數量={len(html_tbl_info)} 列數={html_tbl_info}"
                )
            except Exception:
                pass
        return raw_rows

    def _logout_quietly(self) -> None:
        try:
            btns = self.driver.find_elements(
                By.CSS_SELECTOR,
                "li[ng-click*='loginOut'], a[ng-click*='loginOut'], a[ng-click*='wsLogout']",
            )
            clicked = False
            for btn in btns:
                try:
                    if btn.is_displayed():
                        self._safe_click(btn)
                        clicked = True
                        break
                except Exception:
                    continue
            if not clicked:
                return
            time.sleep(0.5)
            # 若登出時跳出原生 alert/confirm 或網頁確認框，一併按確定完成登出
            try:
                self.driver.switch_to.alert.accept()
                time.sleep(0.4)
            except Exception:
                pass
            self._dismiss_announcement_popup(max_rounds=2)
            print("已登出中華郵政網路郵局。")
        except Exception:
            pass

    def fetch_all_accounts(self) -> list[dict[str, Any]]:
        """登入並抓取所有存簿帳號近六個月交易明細（回傳遮罩後帳號與原始列）。"""
        self.login()
        results: list[dict[str, Any]] = []

        try:
            self._navigate_to_tx_query()
            account_labels = self._list_passbook_accounts()
            for idx, acct_label in enumerate(account_labels):
                if idx > 0:
                    self._navigate_to_tx_query()
                    # 若仍在結果頁，重新點左側「交易明細查詢」回到查詢表單
                    if self.driver.find_elements(By.ID, "resultPage"):
                        links = self.driver.find_elements(By.XPATH, "//a[normalize-space()='交易明細查詢']")
                        for link in links:
                            if link.is_displayed():
                                self._safe_click(link)
                                time.sleep(0.8)
                                break
                self._select_passbook_account(acct_label)
                self._run_six_month_query()
                self._show_all_rows()

                real_acct_no = self._extract_result_account_no(acct_label)
                masked_no = mask_account_no(real_acct_no)
                account_key_hash = compute_account_key_hash(INST_CODE, real_acct_no)
                raw_rows = self._extract_table_rows()
                results.append(
                    {
                        "masked_no": masked_no,
                        "full_account_no": real_acct_no,
                        "account_key_hash": account_key_hash,
                        "raw_rows": raw_rows,
                        "sort_order": "DESC",
                    }
                )
        finally:
            self._logout_quietly()

        return results

    def sync_to_db(
        self,
        *,
        db_path: str | Path = DEFAULT_DB_PATH,
        account_label: str | None = None,
        vault: Any | None = None,
        vault_key: bytes | None = None,
    ) -> dict[str, Any]:
        """執行唯讀同步並寫入 SQLite `bank_transactions`。"""
        init_db(db_path)
        fetched = self.fetch_all_accounts()
        summary_accounts: list[dict[str, Any]] = []
        total_inserted = 0
        total_skipped = 0

        for item in fetched:
            masked_no = item["masked_no"]
            alias = f"{INST_NAME} ({masked_no})"
            if account_label and account_label.strip() and account_label.strip() != "default":
                alias = f"{account_label.strip()} ({masked_no})"

            if vault is not None and vault_key is not None and item.get("full_account_no"):
                from core.vault import save_synced_bank_account_no

                save_synced_bank_account_no(
                    vault,
                    vault_key,
                    INST_CODE,
                    item["full_account_no"],
                    account_label=account_label or "default",
                    masked_no=masked_no,
                    currency="TWD",
                )

            with get_connection(db_path) as conn:
                account_id = ensure_bank_account(
                    conn,
                    INST_CODE,
                    INST_NAME,
                    masked_no,
                    alias=alias,
                    account_type="bank",
                    account_key_hash=item.get("account_key_hash") or None,
                    currency="TWD",
                )
                parsed_rows, latest_balance = parse_post_office_rows(
                    item["raw_rows"],
                    account_id,
                    sort_order=item.get("sort_order", "DESC"),
                )
                sync_log_id = log_sync(
                    conn,
                    account_id=account_id,
                    institution_name=INST_NAME,
                    status="running",
                    message=f"中華郵政存簿 {masked_no} 同步中",
                )
                inserted, skipped = insert_bank_transactions(
                    conn,
                    account_id,
                    parsed_rows,
                    latest_balance=latest_balance,
                    sync_log_id=sync_log_id,
                )
                update_sync_log(
                    conn,
                    sync_log_id,
                    status="success" if parsed_rows else "empty",
                    inserted_count=inserted,
                    skipped_count=skipped,
                    message=f"中華郵政存簿 {masked_no} 同步完成（解析 {len(parsed_rows)} 筆）",
                )
            total_inserted += inserted
            total_skipped += skipped
            summary_accounts.append(
                {
                    "account_id": account_id,
                    "masked_no": masked_no,
                    "parsed": len(parsed_rows),
                    "inserted": inserted,
                    "skipped": skipped,
                    "latest_balance": None if latest_balance is None else str(latest_balance),
                }
            )

        return {
            "accounts": summary_accounts,
            "inserted": total_inserted,
            "skipped": total_skipped,
        }


def _load_vault_post_office_entries(vault_path: Path) -> list[dict[str, str]]:
    from core.vault import EncryptedVault

    if not vault_path.exists():
        raise RuntimeError("找不到 data/vault.db，請先於憑證保險箱設定中華郵政（700）憑證。")

    vault = EncryptedVault(vault_path)
    master_pw = getpass.getpass("請輸入憑證保險箱主密碼：")
    key = vault.unlock(master_pw)

    labels: list[str] = []
    for inst, acct, _fld, _upd in vault.list_entries_detailed():
        if inst == INST_CODE and acct not in labels:
            labels.append(acct)

    entries: list[dict[str, str]] = []
    for label in labels:
        id_no = vault.get_secret(INST_CODE, "id_no", key, account_label=label) or ""
        user_id = vault.get_secret(INST_CODE, "user_id", key, account_label=label) or ""
        password = vault.get_secret(INST_CODE, "password", key, account_label=label) or ""
        if id_no and user_id and password:
            entries.append(
                {
                    "label": label,
                    "id_no": id_no,
                    "user_id": user_id,
                    "password": password,
                    "vault": vault,
                    "vault_key": key,
                }
            )
        else:
            print(f"略過 [{label}]：尚未完整設定 id_no / user_id / password。")
    return entries


def run_cli() -> None:
    from core.db import TEST_DB_PATH, enable_test_mode, is_test_db_path, is_test_mode

    parser = argparse.ArgumentParser(description="中華郵政（700）網路郵局半自動唯讀同步")
    parser.add_argument("--db", default=None, help="SQLite 資料庫路徑（未指定時依正式／測試模式自動切換）")
    parser.add_argument("--vault", default=str(Path("data") / "vault.db"), help="加密保險箱路徑")
    parser.add_argument("--test", action="store_true", help="啟用全局測試模式（改寫入 data/bank_collector_test.db）")
    args = parser.parse_args()

    if args.test:
        enable_test_mode()
    db_path = Path(args.db) if args.db else (TEST_DB_PATH if is_test_mode() else DEFAULT_DB_PATH)
    if is_test_mode() or is_test_db_path(db_path):
        print(f"[TEST MODE] 目前使用測試資料庫：{db_path}（不會異動正式資料）")

    entries = _load_vault_post_office_entries(Path(args.vault))
    if not entries:
        print("找不到完整的中華郵政（700）憑證，請先至保險箱設定身分證號碼、使用者代號與網路密碼。")
        return

    for entry in entries:
        label = entry["label"]
        print(f"開始同步中華郵政 [{label}]（純查詢唯讀模式）...")
        crawler = PostOfficeCrawler(
            id_no=entry["id_no"],
            user_id=entry["user_id"],
            password=entry["password"],
        )
        try:
            res = crawler.sync_to_db(
                db_path=db_path,
                account_label=label,
                vault=entry.get("vault"),
                vault_key=entry.get("vault_key"),
            )
            print(
                f"同步完成 [{label}]：共 {len(res['accounts'])} 個存簿帳戶，"
                f"新增 {res['inserted']} 筆、略過重複 {res['skipped']} 筆。"
            )
            for acc in res["accounts"]:
                bal_txt = acc["latest_balance"] if acc["latest_balance"] is not None else "未知"
                print(
                    f"  - {acc['masked_no']}：新增 {acc['inserted']} / 略過 {acc['skipped']}，最新結存 {bal_txt}"
                )
        finally:
            crawler.close()


if __name__ == "__main__":
    run_cli()
