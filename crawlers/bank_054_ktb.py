"""京城商業銀行（054）個人網路銀行半自動唯讀同步爬蟲。

設計原則：
1. 純帳務唯讀：僅登入並操作「資產總覽」→「臺幣交易明細查詢」，絕不執行轉帳、約定、密碼變更等異動操作。
2. 沿用專案既有 Selenium + `CaptchaDialog`：自動填寫身分證號、使用者代碼與網路密碼，
   直接解碼頁面 `img.form-code` 的 base64 PNG 彈出視窗由使用者人工輸入驗證碼。
3. 零機密外洩：不寫死、不記錄、不印出任何身分證號、使用者代碼、密碼、完整帳號或個人交易附言；
   寫入 `accounts.masked_no` 的自有帳號固定遮罩為 `****{末四碼}`。
4. 明細解析規則：
   - 忽略 PrimeNG 每個 `<td>` 內的行動版標題 `<span class="ui-column-title">`。
   - `票號` 非空時存入 `check_no`，於 UI 視同交易對象顯示於帳號欄。
   - 無卡提款 `CLW{3碼銀行}-{機號}`：`CLW` 非銀行代碼；`machine_bank_code` 存 3 碼銀行、
     `machine_id` 存機號，`remark` 保留原文並加註 `(cardless withdrawal)`。
   - 純數字對方帳號未滿 16 碼一律左側補 `0` 至 16 碼（UI 依各銀行常見帳號長度淡化前導多餘 `0`）。
   - 存入列的 `支出` 欄實為對方／來源資訊（16 碼帳號、中文銀行名、`自存...`、`晶片卡存款`）。
   - 若存入列 `附註` 為自身代碼 `054` 且 `支出` 欄含中文銀行名（例如台新銀行），以中文銀行名解析對方銀行代碼與名稱。
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import re
import tempfile
import time
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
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
from selenium.webdriver.support.ui import WebDriverWait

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
from core.institutions import BANKS, get_institution
from core.normalizer import classify_transaction
from crawlers.captcha_dialog import prompt_captcha_code

LOGIN_URL = "https://netbank.ktb.com.tw/KTBPIB/WebApi/www/#/home"
INST_CODE = "054"
_INST_DEF = get_institution(INST_CODE)
INST_NAME = _INST_DEF.name if _INST_DEF else "京城商業銀行"
ACCOUNT_PAD_LEN = 16

_EMPTY_RESULT_MARKER = "無相關資料"
_CLW_RE = re.compile(r"^CLW([A-Za-z0-9]{3})-([A-Za-z0-9]+)$", re.IGNORECASE)
_MACHINE_CODE_RE = re.compile(r"^([A-Za-z0-9]{3})([A-Za-z0-9]{3})-([A-Za-z0-9]+)$")
_DIGITS_ONLY_RE = re.compile(r"^\d{6,20}$")
_BANK_CODE_3_RE = re.compile(r"^\d{3}$")
_BANK_BRANCH_6_RE = re.compile(r"^(\d{3})(\d{3})$")
_DATETIME_RE = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})(?:\s+(\d{1,2}:\d{2}:\d{2}))?")

# 各銀行常見帳號長度（僅用於 UI 顯示時淡化補滿 16 碼後的前導多餘 0）
TYPICAL_ACCOUNT_LENGTHS: dict[str, int] = {
    "004": 12,
    "005": 12,
    "006": 13,
    "007": 11,
    "008": 12,
    "009": 14,
    "011": 14,
    "012": 14,
    "013": 12,
    "017": 11,
    "048": 14,
    "050": 11,
    "054": 12,
    "103": 13,
    "700": 14,
    "803": 12,
    "805": 14,
    "806": 13,
    "807": 14,
    "808": 13,
    "809": 14,
    "810": 14,
    "812": 14,
    "816": 14,
    "822": 12,
    "823": 14,
    "824": 12,
    "826": 14,
}

# 中文簡稱 -> (銀行代碼, 官方名稱)
_BANK_NAME_ALIASES: dict[str, tuple[str, str]] = {
    "台銀": ("004", "臺灣銀行"),
    "臺銀": ("004", "臺灣銀行"),
    "台灣銀行": ("004", "臺灣銀行"),
    "臺灣銀行": ("004", "臺灣銀行"),
    "土銀": ("005", "臺灣土地銀行"),
    "土地銀行": ("005", "臺灣土地銀行"),
    "合庫": ("006", "合作金庫商業銀行"),
    "合作金庫": ("006", "合作金庫商業銀行"),
    "一銀": ("007", "第一商業銀行"),
    "第一銀行": ("007", "第一商業銀行"),
    "華南": ("008", "華南商業銀行"),
    "華南銀行": ("008", "華南商業銀行"),
    "彰銀": ("009", "彰化商業銀行"),
    "彰化銀行": ("009", "彰化商業銀行"),
    "上海商銀": ("011", "上海商業儲蓄銀行"),
    "台北富邦": ("012", "台北富邦商業銀行"),
    "富邦銀行": ("012", "台北富邦商業銀行"),
    "國泰世華": ("013", "國泰世華商業銀行"),
    "兆豐銀行": ("017", "兆豐國際商業銀行"),
    "王道銀行": ("048", "王道商業銀行"),
    "臺企銀": ("050", "臺灣中小企業銀行"),
    "台企銀": ("050", "臺灣中小企業銀行"),
    "京城銀行": ("054", "京城商業銀行"),
    "中華郵政": ("700", "中華郵政（郵局）"),
    "郵局": ("700", "中華郵政（郵局）"),
    "聯邦銀行": ("803", "聯邦商業銀行"),
    "遠東銀行": ("805", "遠東國際商業銀行"),
    "元大銀行": ("806", "元大商業銀行"),
    "永豐銀行": ("807", "永豐商業銀行"),
    "玉山銀行": ("808", "玉山商業銀行"),
    "凱基銀行": ("809", "凱基商業銀行"),
    "星展銀行": ("810", "星展（台灣）商業銀行"),
    "台新銀行": ("812", "台新國際商業銀行"),
    "台新國際商業銀行": ("812", "台新國際商業銀行"),
    "安泰銀行": ("816", "安泰商業銀行"),
    "中國信託": ("822", "中國信託商業銀行"),
    "中信銀行": ("822", "中國信託商業銀行"),
    "將來銀行": ("823", "將來商業銀行"),
    "連線銀行": ("824", "連線商業銀行（LINE Bank）"),
    "line bank": ("824", "連線商業銀行（LINE Bank）"),
    "樂天銀行": ("826", "樂天國際商業銀行"),
}


def mask_account_no(account_no: str) -> str:
    """遮罩自有京城銀行帳號（僅供 accounts.masked_no 顯示），保留末五碼。"""
    digits = re.sub(r"\D", "", str(account_no or ""))
    if len(digits) >= 5:
        return f"****{digits[-5:]}"
    if digits:
        return f"****{digits}"
    return "****"


def normalize_text(text: str) -> str:
    """NFKC 正規化並壓縮多餘空白。"""
    raw = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", " ", raw).strip()


def pad_account_16(account: str) -> str:
    """純數字帳號未滿 16 碼者左側補 0 至 16 碼；已達 16 碼以上則保留原樣。"""
    cleaned = re.sub(r"\s+", "", normalize_text(account))
    if cleaned.isdigit() and len(cleaned) < ACCOUNT_PAD_LEN:
        return cleaned.zfill(ACCOUNT_PAD_LEN)
    return cleaned


def split_account_padding(account: str, bank_code: str = "") -> tuple[str, str]:
    """依銀行常見帳號長度拆出 `(前導多餘0, 主要帳號)`，供前端淡化顯示。"""
    acct = str(account or "").strip()
    if not acct.isdigit() or len(acct) <= 4:
        return "", acct
    typical_len = TYPICAL_ACCOUNT_LENGTHS.get(str(bank_code or "").strip(), 12)
    if len(acct) <= typical_len:
        return "", acct
    pad_count = len(acct) - typical_len
    leading = acct[:pad_count]
    if leading and set(leading) == {"0"}:
        return leading, acct[pad_count:]
    # 若多餘位數不都是 0，僅淡化實際存在的前導 0
    m = re.match(r"^(0+)([1-9].*)$", acct)
    if m:
        return m.group(1), m.group(2)
    return "", acct


def parse_decimal_amount(raw: str) -> Decimal | None:
    """解析金額字串，非純數值回傳 None。"""
    cleaned = normalize_text(raw).replace(",", "").replace("$", "").replace("NT", "")
    cleaned = cleaned.replace("TWD", "").replace("元", "").strip()
    if not cleaned:
        return None
    if re.fullmatch(r"\(\s*\d+(?:\.\d+)?\s*\)", cleaned):
        cleaned = "-" + cleaned.strip("() ")
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", cleaned):
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def parse_ktb_datetime(raw: str) -> tuple[str, str]:
    """將 `YYYY/MM/DD HH:MM:SS` 轉為 `(tx_date, tx_datetime)`。"""
    cleaned = normalize_text(raw)
    m = _DATETIME_RE.search(cleaned)
    if not m:
        return "", cleaned
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    t = m.group(4) or "00:00:00"
    if len(t) == 7:
        t = "0" + t
    date_iso = f"{y:04d}-{mo:02d}-{d:02d}"
    return date_iso, f"{date_iso} {t}"


def resolve_bank_by_code(code: str) -> str:
    """依 3 碼銀行代碼取得官方名稱。"""
    target = str(code or "").strip()
    if not target:
        return ""
    for inst in BANKS:
        if inst.code == target:
            return inst.name
    return ""


def resolve_bank_by_name(name: str) -> tuple[str, str] | None:
    """依中文銀行名稱／簡稱反查 `(bank_code, bank_name)`。"""
    cleaned = normalize_text(name)
    if not cleaned:
        return None
    key_lower = cleaned.lower()
    if key_lower in _BANK_NAME_ALIASES:
        return _BANK_NAME_ALIASES[key_lower]
    for alias, pair in _BANK_NAME_ALIASES.items():
        if alias in key_lower:
            return pair
    for inst in BANKS:
        if cleaned == inst.name or cleaned in inst.name:
            return inst.code, inst.name
    return None


def _compute_dedup_hash(
    account_key: str,
    raw_date: str,
    raw_summary: str,
    raw_withdrawal: str,
    raw_deposit: str,
    raw_balance: str,
    raw_note: str,
    raw_memo: str,
    raw_check_no: str,
    occurrence: int,
) -> str:
    """僅以原始交易內容計算雜湊（帳戶同一性已先於外層以機構＋帳號全碼雜湊確認）。"""
    _ = account_key
    payload = "|".join(
        [
            raw_date,
            raw_check_no,
            raw_summary,
            raw_withdrawal,
            raw_deposit,
            raw_balance,
            raw_note,
            raw_memo,
            str(occurrence),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class _PrimeNgTableParser(HTMLParser):
    """解析 PrimeNG `ui-table-wrapper` HTML，自動忽略 `.ui-column-title` 行動版標題。"""

    def __init__(self) -> None:
        super().__init__()
        self.in_tbody = False
        self.in_tr = False
        self.in_td = False
        self.skip_title_depth = 0
        self.current_row: list[str] = []
        self.current_cell: list[str] = []
        self.rows: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        cls = attr_map.get("class", "")
        if tag == "tbody":
            self.in_tbody = True
        elif self.in_tbody and tag == "tr":
            self.in_tr = True
            self.current_row = []
        elif self.in_tr and tag == "td":
            self.in_td = True
            self.current_cell = []
        elif self.in_td and tag == "span" and "ui-column-title" in cls.split():
            self.skip_title_depth = 1
        elif self.skip_title_depth > 0 and tag == "span":
            self.skip_title_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if self.skip_title_depth > 0 and tag == "span":
            self.skip_title_depth -= 1
        elif tag == "td" and self.in_td:
            text = normalize_text("".join(self.current_cell))
            self.current_row.append(text)
            self.in_td = False
            self.current_cell = []
        elif tag == "tr" and self.in_tr:
            if any(cell for cell in self.current_row):
                self.rows.append(self.current_row)
            self.in_tr = False
            self.current_row = []
        elif tag == "tbody":
            self.in_tbody = False

    def handle_data(self, data: str) -> None:
        if self.in_td and self.skip_title_depth == 0:
            self.current_cell.append(data)


def parse_ktb_html_table(html: str) -> list[list[str]]:
    """從 `div.ui-table-wrapper` HTML 擷取 8 欄交易文字陣列（自動略過無資料提示列）。"""
    parser = _PrimeNgTableParser()
    parser.feed(str(html or ""))
    out: list[list[str]] = []
    for row in parser.rows:
        if len(row) == 1 and _EMPTY_RESULT_MARKER in row[0]:
            continue
        if len(row) >= 8:
            out.append(row[:8])
    return out


def parse_ktb_rows(
    raw_rows: list[list[str]],
    account_no: str,
) -> tuple[list[dict[str, Any]], Decimal | None]:
    """依已核准的京城銀行（054）規則解析 8 欄原始列為 `bank_transactions` 字典清單。"""
    account_key = mask_account_no(account_no)
    occ_counter: dict[tuple[str, ...], int] = {}
    parsed: list[dict[str, Any]] = []
    latest_balance: Decimal | None = None

    for cells in raw_rows:
        if len(cells) < 8:
            continue
        raw_date, raw_check_no, raw_summary, raw_w, raw_d, raw_bal, raw_note, raw_memo = (
            normalize_text(c) for c in cells[:8]
        )
        if not raw_date or _EMPTY_RESULT_MARKER in raw_date:
            continue

        tx_date, tx_datetime = parse_ktb_datetime(raw_date)
        check_no = raw_check_no
        summary = raw_summary
        balance_after = parse_decimal_amount(raw_bal)
        if latest_balance is None and balance_after is not None:
            latest_balance = balance_after

        withdrawal = Decimal("0")
        deposit = Decimal("0")
        counterparty_bank_code = ""
        counterparty_bank_name = ""
        counterparty_account = ""
        branch_code = ""
        machine_bank_code = ""
        machine_id = ""
        remarks: list[str] = []
        memos: list[str] = []

        dep_val = parse_decimal_amount(raw_d)
        is_deposit = dep_val is not None and dep_val > 0

        if is_deposit:
            deposit = dep_val or Decimal("0")
            # 存入列的「支出」欄實為對方帳號、銀行中文名、自存或晶片卡存款等資訊
            if raw_w:
                compact_w = re.sub(r"\s+", "", raw_w)
                if _DIGITS_ONLY_RE.match(compact_w):
                    counterparty_account = pad_account_16(compact_w)
                else:
                    matched_bank = resolve_bank_by_name(raw_w)
                    if matched_bank:
                        counterparty_bank_code, counterparty_bank_name = matched_bank
                    else:
                        remarks.append(raw_w)
        else:
            w_val = parse_decimal_amount(raw_w)
            if w_val is not None:
                withdrawal = w_val

        # 解析「附註」欄（3 碼銀行／分行代碼，或 6 碼銀行+分行代碼如 054003）
        compact_note = re.sub(r"\s+", "", raw_note)
        if compact_note:
            m_bb = _BANK_BRANCH_6_RE.match(compact_note)
            if m_bb:
                b_code, br_code = m_bb.group(1), m_bb.group(2)
                machine_bank_code = b_code
                branch_code = br_code
                if not counterparty_bank_code:
                    counterparty_bank_code = b_code
                    counterparty_bank_name = resolve_bank_by_code(b_code)
            elif _BANK_CODE_3_RE.match(compact_note):
                # 現金T 自存等本行臨櫃／ATM 存款，附註為分行代碼
                if is_deposit and any("自存" in r for r in remarks):
                    branch_code = compact_note
                elif not counterparty_bank_code:
                    # 若已由「支出」欄中文銀行名解析出對方銀行，不以附註 054 覆蓋
                    counterparty_bank_code = compact_note
                    counterparty_bank_name = resolve_bank_by_code(compact_note)

        # 解析「摘要/留言」欄
        compact_memo = re.sub(r"\s+", "", raw_memo)
        if compact_memo:
            m_clw = _CLW_RE.match(compact_memo)
            m_mach = _MACHINE_CODE_RE.match(compact_memo)
            if m_clw:
                # CLW 為無卡提款（Cardless Withdrawal），尾碼非機號亦非交易序號；
                # remark 保持空白，原文保留於 memo 供備查
                bank3 = m_clw.group(1).upper()
                machine_bank_code = bank3
                memos.append(raw_memo)
            elif m_mach:
                machine_bank_code = m_mach.group(2).upper()
                machine_id = m_mach.group(3).upper()
                remarks.append(compact_memo)
            elif _DIGITS_ONLY_RE.match(compact_memo) and not counterparty_account:
                counterparty_account = pad_account_16(compact_memo)
            else:
                memos.append(raw_memo)

        amount = deposit - withdrawal
        remark_str = " / ".join(r for r in remarks if r)
        memo_str = " / ".join(m for m in memos if m)

        occ_key = (
            raw_date,
            raw_check_no,
            raw_summary,
            raw_w,
            raw_d,
            raw_bal,
            raw_note,
            raw_memo,
        )
        occ = occ_counter.get(occ_key, 0)
        occ_counter[occ_key] = occ + 1
        dedup_hash = _compute_dedup_hash(
            account_key=account_key,
            raw_date=raw_date,
            raw_summary=raw_summary,
            raw_withdrawal=raw_w,
            raw_deposit=raw_d,
            raw_balance=raw_bal,
            raw_note=raw_note,
            raw_memo=raw_memo,
            raw_check_no=raw_check_no,
            occurrence=occ,
        )

        desc_for_cat = " ".join(
            part for part in (counterparty_bank_name, remark_str, memo_str, check_no) if part
        ).strip()
        try:
            cat, _is_internal = classify_transaction(
                desc_for_cat,
                amount,
                tx_type=summary,
                counterparty_account=counterparty_account,
            )
        except Exception:
            cat = CAT_UNCATEGORIZED
        cat = cat or CAT_UNCATEGORIZED

        raw_json = json.dumps(
            {
                "交易日": raw_date,
                "票號": raw_check_no,
                "摘要": raw_summary,
                "支出": raw_w,
                "存入": raw_d,
                "餘額": raw_bal,
                "附註": raw_note,
                "摘要/留言": raw_memo,
            },
            ensure_ascii=False,
        )

        parsed.append(
            {
                "tx_date": tx_date,
                "tx_datetime": tx_datetime,
                "summary": summary,
                "reversal_mark": "",
                "withdrawal": str(withdrawal),
                "deposit": str(deposit),
                "amount": str(amount),
                "balance_after": None if balance_after is None else str(balance_after),
                "remark": remark_str,
                "memo": memo_str,
                "counterparty_bank_code": counterparty_bank_code,
                "counterparty_bank_name": counterparty_bank_name,
                "counterparty_account": counterparty_account,
                "counterparty_name": "",
                "branch_code": branch_code,
                "check_no": check_no,
                "machine_bank_code": machine_bank_code,
                "machine_id": machine_id,
                "fee": "0",
                "tx_seq": "",
                "category": cat,
                "is_internal_transfer": False,
                "raw_json": raw_json,
                "dedup_hash": dedup_hash,
            }
        )

    return parsed, latest_balance


class KtbCrawler:
    """京城商業銀行（054）個人網路銀行 Selenium 唯讀爬蟲。"""

    def __init__(
        self,
        headless: bool = False,
        driver: webdriver.Chrome | None = None,
    ) -> None:
        self._external_driver = driver is not None
        if driver is not None:
            self.driver = driver
        else:
            opts = webdriver.ChromeOptions()
            if headless:
                opts.add_argument("--headless=new")
            opts.add_argument("--disable-gpu")
            opts.add_argument("--window-size=1280,900")
            self.driver = webdriver.Chrome(options=opts)
        self.wait = WebDriverWait(self.driver, 20)

    def close(self) -> None:
        if self._external_driver:
            return
        try:
            self.driver.quit()
        except Exception:
            pass

    def _save_captcha_image(self, target_path: Path) -> bool:
        """從 `img.form-code` 直接解碼 data URI base64 PNG；失敗則退回元素截圖。"""
        try:
            img_el = self.wait.until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "img.form-code"))
            )
            src = (img_el.get_attribute("src") or "").strip()
            if src.startswith("data:image/") and "," in src:
                b64_data = src.split(",", 1)[1]
                target_path.write_bytes(base64.b64decode(b64_data))
                return True
            img_el.screenshot(str(target_path))
            return True
        except Exception:
            return False

    def _refresh_captcha(self) -> None:
        try:
            btn = self.driver.find_element(
                By.XPATH,
                "//button[contains(normalize-space(.), '重新產生')]",
            )
            btn.click()
            time.sleep(0.6)
        except Exception:
            pass

    def _dismiss_confirm_dialogs(self, max_rounds: int = 6) -> int:
        """迴圈關閉登入後可能堆疊的多層 Angular Material `confirm-dialog` 公告。"""
        closed = 0
        for _ in range(max_rounds):
            try:
                dialogs = self.driver.find_elements(By.CSS_SELECTOR, "confirm-dialog button")
                visible_btns = [b for b in dialogs if b.is_displayed()]
                if not visible_btns:
                    break
                # 最上層通常為 DOM 最後一個 dialog
                target = visible_btns[-1]
                self.driver.execute_script("arguments[0].click();", target)
                closed += 1
                time.sleep(0.4)
            except (StaleElementReferenceException, NoSuchElementException):
                time.sleep(0.3)
        return closed

    def _login(self, id_no: str, user_id: str, password: str) -> None:
        self.driver.get(LOGIN_URL)
        id_input = self.wait.until(
            EC.visibility_of_element_located(
                (By.CSS_SELECTOR, 'input[placeholder="身分證字號/統一編號"]')
            )
        )
        user_input = self.driver.find_element(
            By.CSS_SELECTOR, 'input[placeholder="使用者代碼"]'
        )
        pwd_input = self.driver.find_element(
            By.CSS_SELECTOR, 'input[placeholder="網路銀行密碼"]'
        )
        cap_input = self.driver.find_element(
            By.CSS_SELECTOR, 'input[placeholder="圖形驗證碼"]'
        )
        submit_btn = self.driver.find_element(
            By.CSS_SELECTOR, 'div.loginForm button[type="submit"]'
        )

        id_input.clear()
        id_input.send_keys(id_no)
        user_input.clear()
        user_input.send_keys(user_id)
        pwd_input.clear()
        pwd_input.send_keys(password)

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            captcha_path = Path(tmp.name)

        try:
            self._save_captcha_image(captcha_path)
            dialog_res = prompt_captcha_code(
                captcha_path,
                title="京城銀行（054）圖形驗證碼",
                allow_manual_fallback=True,
            )
            if dialog_res.status == "cancelled":
                raise RuntimeError("使用者已取消驗證碼輸入。")
            if dialog_res.submitted:
                cap_input.clear()
                cap_input.send_keys(dialog_res.code)
                self.driver.execute_script(
                    "arguments[0].scrollIntoView({block: 'center'});", submit_btn
                )
                time.sleep(0.15)
                self.driver.execute_script("arguments[0].click();", submit_btn)
            else:
                print("已切換為瀏覽器手動模式，請在 Chrome 完成驗證碼輸入與登入...")
        finally:
            try:
                captcha_path.unlink(missing_ok=True)
            except Exception:
                pass

        # 等待離開登入頁或出現公告彈窗／資產總覽
        WebDriverWait(self.driver, 25).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, "asset-summary")
            or d.find_elements(By.CSS_SELECTOR, "confirm-dialog")
            or d.find_elements(By.CSS_SELECTOR, "li.account a.icon-user-circle-o")
        )
        time.sleep(0.8)
        self._dismiss_confirm_dialogs()

    def _logout_quietly(self) -> None:
        try:
            links = self.driver.find_elements(
                By.CSS_SELECTOR, "li.account a.icon-user-circle-o"
            )
            if not links:
                return
            self.driver.execute_script("arguments[0].click();", links[0])
            confirm_btn = WebDriverWait(self.driver, 8).until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        "//div[contains(@class,'ui-confirmdialog')]"
                        "//button[.//span[normalize-space(.)='確定']]",
                    )
                )
            )
            confirm_btn.click()
            time.sleep(0.5)
        except Exception:
            pass

    def _open_first_account_detail(self) -> str:
        """從 `asset-summary` 點擊第一個存款帳號並回傳帳號文字。"""
        acct_span = self.wait.until(
            EC.element_to_be_clickable(
                (By.CSS_SELECTOR, "asset-summary p-table span.accountDetail")
            )
        )
        raw_label = normalize_text(acct_span.text)
        m = re.search(r"\d{8,16}", raw_label)
        acct_no = m.group(0) if m else "****"
        self.driver.execute_script("arguments[0].click();", acct_span)
        self.wait.until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "twd-trans-detail"))
        )
        time.sleep(0.8)
        return acct_no

    def _fetch_table_html(self) -> str:
        try:
            wrapper = WebDriverWait(self.driver, 15).until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "div.ui-table-wrapper")
                )
            )
            return wrapper.get_attribute("outerHTML") or ""
        except TimeoutException:
            return ""

    def _click_month_button_if_exists(self, month_label: str) -> bool:
        """嘗試點擊快速月份查詢按鈕（例如 `2026/12`）。"""
        btns = self.driver.find_elements(
            By.XPATH,
            f"//twd-trans-detail//button[normalize-space(.)='{month_label}']",
        )
        if not btns:
            return False
        self.driver.execute_script("arguments[0].click();", btns[0])
        time.sleep(1.2)
        return True

    def sync_to_db(
        self,
        id_no: str,
        user_id: str,
        password: str,
        db_path: Path = DEFAULT_DB_PATH,
        month_label: str | None = None,
        manual_query: bool = False,
        vault: Any | None = None,
        vault_key: bytes | None = None,
        vault_label: str = "default",
    ) -> dict[str, Any]:
        """登入京城銀行並將交易明細去重寫入 SQLite。"""
        init_db(db_path)
        conn = get_connection(db_path)
        sync_log_id = log_sync(
            conn,
            None,
            INST_NAME,
            "running",
            message="開始同步京城銀行明細",
        )
        conn.commit()
        try:
            self._login(id_no, user_id, password)
            try:
                acct_no = self._open_first_account_detail()
                if manual_query:
                    parsed: list[dict[str, Any]] = []
                    latest_balance = None
                    batch_idx = 0
                    while True:
                        batch_idx += 1
                        input(
                            f"\n[054][手動模式 第 {batch_idx} 段] 請在 Chrome 瀏覽器手動選擇日期區間並點擊「查詢」。\n"
                            "確認明細表格已顯示完成後，請按 Enter 開始擷取： "
                        )
                        table_html = self._fetch_table_html()
                        raw_rows = parse_ktb_html_table(table_html)
                        batch_parsed, batch_balance = parse_ktb_rows(raw_rows, acct_no)
                        parsed.extend(batch_parsed)
                        if batch_balance is not None and latest_balance is None:
                            latest_balance = batch_balance
                        print(f"[054] 已擷取第 {batch_idx} 段，共解析 {len(batch_parsed)} 筆明細。")
                        cont = input("是否繼續在同一個畫面查詢下一段區間？（輸入 y 繼續，直接按 Enter 結束並寫入）： ").strip().lower()
                        if cont != "y":
                            break
                else:
                    if month_label and not self._click_month_button_if_exists(month_label):
                        print(
                            f"[054] 警告：畫面上找不到快速查詢按鈕「{month_label}」，"
                            "將改抓目前預設顯示的表格（如需查詢自訂日期區間，請加上 --manual）。"
                        )
                    table_html = self._fetch_table_html()
                    raw_rows = parse_ktb_html_table(table_html)
                    parsed, latest_balance = parse_ktb_rows(raw_rows, acct_no)
            finally:
                self._logout_quietly()

            masked_no = mask_account_no(acct_no)
            if vault is not None and vault_key is not None and acct_no:
                from core.vault import save_synced_bank_account_no

                save_synced_bank_account_no(
                    vault,
                    vault_key,
                    INST_CODE,
                    acct_no,
                    account_label=vault_label,
                    masked_no=masked_no,
                    currency="TWD",
                )
            account_key_hash = compute_account_key_hash(INST_CODE, acct_no, currency="TWD")
            account_id = ensure_bank_account(
                conn,
                inst_code=INST_CODE,
                inst_name=INST_NAME,
                masked_no=masked_no,
                alias=f"京城銀行 {masked_no}",
                account_key_hash=account_key_hash,
                currency="TWD",
            )
            inserted, skipped = insert_bank_transactions(
                conn,
                account_id=account_id,
                rows=parsed,
                latest_balance=latest_balance,
                sync_log_id=sync_log_id,
            )
            msg = f"新增 {inserted} 筆，略過 {skipped} 筆（共解析 {len(parsed)} 筆）"
            update_sync_log(
                conn,
                sync_log_id,
                status="success",
                inserted_count=inserted,
                skipped_count=skipped,
                message=msg,
            )
            conn.commit()
            return {
                "status": "success",
                "account_masked": masked_no,
                "parsed": len(parsed),
                "inserted": inserted,
                "skipped": skipped,
                "message": msg,
            }
        except Exception as exc:
            update_sync_log(conn, sync_log_id, status="error", message=str(exc))
            conn.commit()
            raise
        finally:
            conn.close()


def _load_vault_ktb_entries(vault_path: Path) -> list[dict[str, str]]:
    from core.vault import EncryptedVault

    if not vault_path.exists():
        raise RuntimeError("找不到 data/vault.db，請先於憑證保險箱設定京城銀行（054）憑證。")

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


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="京城銀行（054）網路銀行唯讀同步爬蟲")
    p.add_argument("--db", default=None, help="SQLite 資料庫路徑（未指定時依正式／測試模式自動切換）")
    p.add_argument("--vault", default=str(Path("data") / "vault.db"), help="加密保險箱路徑")
    p.add_argument("--test", action="store_true", help="啟用全局測試模式（改寫入 data/bank_collector_test.db）")
    p.add_argument("--headless", action="store_true", help="使用無頭瀏覽器模式")
    p.add_argument("--month", default=None, help="指定快速查詢月份（格式 YYYY/MM）")
    p.add_argument(
        "--manual",
        action="store_true",
        help="進入明細頁後暫停，由使用者在瀏覽器手動選取日期區間並按查詢，再按 Enter 擷取（可連續多段）",
    )
    return p.parse_args()


def main() -> None:
    from core.db import TEST_DB_PATH, enable_test_mode, is_test_db_path, is_test_mode

    args = _parse_args()
    if args.manual and args.headless:
        print("[054] 錯誤：--manual 需要操作瀏覽器畫面，不可與 --headless 同時使用。")
        return
    if args.test:
        enable_test_mode()
    db_path = Path(args.db) if args.db else (TEST_DB_PATH if is_test_mode() else DEFAULT_DB_PATH)
    if is_test_mode() or is_test_db_path(db_path):
        print(f"[TEST MODE] 目前使用測試資料庫：{db_path}（不會異動正式資料）")

    entries = _load_vault_ktb_entries(Path(args.vault))
    if not entries:
        print("找不到完整的京城銀行（054）憑證，請先至保險箱設定身分證號碼、使用者代號與網路密碼。")
        return

    month_label = None if args.manual else (args.month or datetime.now().strftime("%Y/%m"))
    for entry in entries:
        label = entry["label"]
        print(f"開始同步京城銀行 [{label}]（純查詢唯讀模式）...")
        crawler = KtbCrawler(headless=args.headless)
        try:
            result = crawler.sync_to_db(
                id_no=entry["id_no"],
                user_id=entry["user_id"],
                password=entry["password"],
                db_path=db_path,
                month_label=month_label,
                manual_query=args.manual,
                vault=entry.get("vault"),
                vault_key=entry.get("vault_key"),
                vault_label=label,
            )
            print(f"[054] 同步完成 [{label}]：{result['message']}")
        finally:
            crawler.close()


if __name__ == "__main__":
    main()
