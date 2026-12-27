"""臺灣新光商業銀行（103）個人網路銀行半自動唯讀同步爬蟲。

設計原則：
1. 純帳務唯讀：僅登入並操作「帳戶總覽」與「臺/外幣交易明細查詢」，絕不執行轉帳、約定、密碼變更等異動操作。
2. 沿用專案既有 Selenium + `CaptchaDialog`：自動填寫身分證號、用戶代號與理財密碼，
   將 `#generalTab .imgVerify img`（4 張獨立 base64 圖片）水平合成為單張圖片彈出視窗由使用者人工輸入驗證碼。
3. 零機密外洩：不寫死、不記錄、不印出任何身分證號、用戶代號、密碼、完整帳號或個人交易附言；
   寫入 `accounts.masked_no` 的自有帳號固定遮罩為 `****{末五碼}`。
4. 實測 DOM 解析規則（`table.sectionTable.forPrint`）：
   - 無資料提示：`.notification.notification--error`（例如 `MS05:讀不到符合條件的資料`）。
   - 忽略 `<td class="hidden" data-th="摘要">` 重複隱藏欄。
   - `交易日` 以 `<br>` 分隔日期與時間（支援 `YYYY/MM/DD` 與民國 `YYY/MM/DD`）。
   - `代理行`：純 4 碼數字僅寫入 `branch_code`（不自動將對方銀行設為 `103`）；`{3碼銀行代碼} {銀行名}` 拆為對方銀行代碼與名稱。
   - `備註1 / 備註2<br>對方帳號`：以 `<br>` 拆為備註與對方帳號；若 `備註1` 與 `對方帳號` 相同則省略 `備註1`（其餘有效備註1／備註2 共同顯示於 `remark` 欄位，並忽略 `--` 佔位字及去重）；保留原始 `*` 遮罩，純數字 `< 16` 碼對方帳號於計算 `dedup_hash` 後左補 `0` 至 16 碼。
   - 登出流程：點擊 `a.headerLogout.btn.btn-primary`（會員登出）後點擊 `a.btn.btn-default.js-cancel[data-fancybox-close="true"]`。
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import io
import json
import re
import tempfile
import time
import unicodedata
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchElementException,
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
from crawlers.bank_054_ktb import (
    mask_account_no,
    pad_account_16,
    resolve_bank_by_code,
    resolve_bank_by_name,
)
from crawlers.captcha_dialog import prompt_captcha_code

LOGIN_URL = "https://nbank.skbank.com.tw/"
SUMMARY_URL = "https://nbank.skbank.com.tw/zh-TW/AccountQuery/QueryAcctSummary/"
DETAIL_URL = "https://nbank.skbank.com.tw/zh-TW/AccountQuery/QueryAcctDetail/"
INST_CODE = "103"
_INST_DEF = get_institution(INST_CODE)
INST_NAME = _INST_DEF.name if _INST_DEF else "臺灣新光商業銀行"

_EMPTY_MARKERS = ("MS05", "讀不到符合條件的資料", "查無", "無相關資料", "無交易", "無符合")
_DATETIME_RE = re.compile(
    r"(\d{2,4})[/\-.](\d{1,2})[/\-.](\d{1,2})(?:\s+(\d{1,2}:\d{2}(?::\d{2})?))?"
)
_DIGITS_ONLY_RE = re.compile(r"^\d{6,20}$")
_BRANCH_DIGITS_RE = re.compile(r"^\d{3,4}$")
_BANK_CODE_AND_NAME_RE = re.compile(r"^(\d{3})\s+(.+)$")


def normalize_text(text: str) -> str:
    """NFKC 正規化並壓縮多餘空白。"""
    raw = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", " ", raw).strip()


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


def parse_skbank_datetime(raw: str) -> tuple[str, str]:
    """將西元／民國日期時間轉為 `(tx_date, tx_datetime)`。"""
    cleaned = normalize_text(raw)
    m = _DATETIME_RE.search(cleaned)
    if not m:
        return "", cleaned
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if y < 1911:
        y += 1911
    t = m.group(4) or "00:00:00"
    parts = t.split(":")
    if len(parts) == 2:
        t = f"{int(parts[0]):02d}:{int(parts[1]):02d}:00"
    elif len(parts) == 3:
        t = f"{int(parts[0]):02d}:{int(parts[1]):02d}:{int(parts[2]):02d}"
    date_iso = f"{y:04d}-{mo:02d}-{d:02d}"
    return date_iso, f"{date_iso} {t}"


def _same_account_token(note_token: str, acct_part: str) -> bool:
    """判斷備註1 是否與對方帳號相同（忽略空白；純數字另比對去前導零後是否相同）。"""
    t_compact = re.sub(r"\s+", "", note_token)
    a_compact = re.sub(r"\s+", "", acct_part)
    if not t_compact or not a_compact:
        return False
    if t_compact == a_compact:
        return True
    if t_compact.isdigit() and a_compact.isdigit():
        return t_compact.lstrip("0") == a_compact.lstrip("0")
    return False


def _split_note_and_account(raw_cell: str) -> tuple[str, str]:
    """拆解新光銀行 `備註1 / 備註2<br>對方帳號` 欄位。"""
    lines = [normalize_text(part) for part in str(raw_cell or "").split("\n")]
    lines = [line for line in lines if line]
    if not lines:
        return "", ""
    if len(lines) == 1:
        note_part = lines[0]
        acct_part = ""
    else:
        note_part = " / ".join(lines[:-1])
        acct_part = lines[-1].strip()

    raw_tokens = [t.strip() for t in note_part.split("/")]
    # 備註1 若與對方帳號相同則省略
    if raw_tokens and acct_part and _same_account_token(raw_tokens[0], acct_part):
        raw_tokens = raw_tokens[1:]

    # 清除無意義的佔位字（如 `--`），其餘有效備註1與備註2共同保留並去重
    dedup_tokens: list[str] = []
    for tok in raw_tokens:
        if not tok or tok in ("--", "-"):
            continue
        if tok not in dedup_tokens:
            dedup_tokens.append(tok)
    cleaned_note = " / ".join(dedup_tokens)
    return cleaned_note, acct_part


def _parse_agent_bank(raw_agent: str) -> tuple[str, str, str]:
    """解析 `代理行` 欄為 `(branch_code, counterparty_bank_code, counterparty_bank_name)`。"""
    cleaned = normalize_text(raw_agent)
    if not cleaned:
        return "", "", ""
    m_pair = _BANK_CODE_AND_NAME_RE.match(cleaned)
    if m_pair:
        b_code = m_pair.group(1)
        b_name = resolve_bank_by_code(b_code) or m_pair.group(2).strip()
        return "", b_code, b_name
    if re.fullmatch(r"\d{4}", cleaned):
        return cleaned, "", ""
    if _BRANCH_DIGITS_RE.match(cleaned):
        return "", cleaned, resolve_bank_by_code(cleaned)
    matched = resolve_bank_by_name(cleaned)
    if matched:
        return "", matched[0], matched[1]
    return "", "", ""


def _compute_dedup_hash(
    raw_date: str,
    raw_agent: str,
    raw_summary: str,
    raw_withdrawal: str,
    raw_deposit: str,
    raw_balance: str,
    raw_note_acct: str,
    occurrence: int,
) -> str:
    """僅以原始交易內容計算雜湊（帳戶同一性已先於外層以機構＋帳號全碼雜湊確認）。"""
    payload = "|".join(
        [
            raw_date,
            raw_agent,
            raw_summary,
            raw_withdrawal,
            raw_deposit,
            raw_balance,
            raw_note_acct,
            str(occurrence),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class _SkbankDetailTableParser(HTMLParser):
    """解析新光銀行 `table.sectionTable.forPrint` HTML。

    - 忽略 `<td class="hidden">` / `<th class="hidden">` 隱藏欄位。
    - 將 `<br>` 轉為 `\\n`，保留 `交易日` 與 `備註1 / 備註2\\n對方帳號` 換行結構。
    """

    def __init__(self) -> None:
        super().__init__()
        self._in_target = False
        self._table_depth = 0
        self._in_tbody = False
        self._in_tr = False
        self._in_td = False
        self._skip_td = False
        self._current_cell: list[str] = []
        self._current_row: list[tuple[str, str]] = []
        self._cur_data_th = ""
        self.rows: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        cls_tokens = set(attr_map.get("class", "").split())
        if tag == "table":
            if not self._in_target and ("sectionTable" in cls_tokens or "forPrint" in cls_tokens):
                self._in_target = True
                self._table_depth = 1
                return
            if self._in_target:
                self._table_depth += 1
        elif self._in_target and self._table_depth == 1:
            if tag == "tbody":
                self._in_tbody = True
            elif self._in_tbody and tag == "tr":
                self._in_tr = True
                self._current_row = []
            elif self._in_tr and tag == "td":
                self._in_td = True
                self._skip_td = "hidden" in cls_tokens
                self._cur_data_th = normalize_text(attr_map.get("data-th", ""))
                self._current_cell = []
            elif self._in_td and not self._skip_td and tag == "br":
                self._current_cell.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if not self._in_target:
            return
        if tag == "table":
            self._table_depth -= 1
            if self._table_depth == 0:
                self._in_target = False
            return
        if self._table_depth == 1:
            if tag == "td" and self._in_td:
                if not self._skip_td:
                    raw_text = "".join(self._current_cell)
                    self._current_row.append((self._cur_data_th, raw_text))
                self._in_td = False
                self._skip_td = False
                self._current_cell = []
            elif tag == "tr" and self._in_tr:
                if self._current_row:
                    row_dict: dict[str, str] = {}
                    for idx, (label, val) in enumerate(self._current_row):
                        key = label or f"col_{idx}"
                        row_dict[key] = val.strip()
                    if any(v for v in row_dict.values()):
                        self.rows.append(row_dict)
                self._in_tr = False
                self._current_row = []
            elif tag == "tbody":
                self._in_tbody = False

    def handle_data(self, data: str) -> None:
        if self._in_td and not self._skip_td:
            self._current_cell.append(data)


def parse_skbank_html_table(html: str) -> list[dict[str, str]]:
    """從明細頁面或表格 HTML 擷取 `table.sectionTable.forPrint` 資料列。"""
    text = str(html or "")
    if any(m in text for m in ("MS05:", "讀不到符合條件的資料")) and "sectionTable" not in text:
        return []
    parser = _SkbankDetailTableParser()
    parser.feed(text)
    return parser.rows


def _get_field(row: dict[str, str], *prefixes: str) -> str:
    for prefix in prefixes:
        for k, v in row.items():
            if k.startswith(prefix):
                return v
    return ""


def parse_skbank_rows(
    raw_rows: list[dict[str, str]],
    account_no: str,
    currency: str = "TWD",
) -> tuple[list[dict[str, Any]], Decimal | None]:
    """解析新光銀行（103）交易明細列為 `bank_transactions` 字典清單。"""
    _ = account_no
    occ_counter: dict[tuple[str, ...], int] = {}
    parsed: list[dict[str, Any]] = []
    latest_balance: Decimal | None = None

    for row in raw_rows:
        raw_date_multiline = _get_field(row, "交易日", "日期")
        raw_date = normalize_text(raw_date_multiline.replace("\n", " "))
        if not raw_date or any(m in raw_date for m in _EMPTY_MARKERS):
            continue
        tx_date, tx_datetime = parse_skbank_datetime(raw_date)
        if not tx_date:
            continue

        raw_seq = normalize_text(_get_field(row, "序號"))
        raw_agent = normalize_text(_get_field(row, "代理行"))
        raw_summary = normalize_text(_get_field(row, "摘要"))
        raw_w = normalize_text(_get_field(row, "支出", "提款"))
        raw_d = normalize_text(_get_field(row, "存入", "存款"))
        raw_bal = normalize_text(_get_field(row, "帳戶餘額", "餘額"))
        raw_note_acct = _get_field(row, "備註1", "備註")

        balance_after = parse_decimal_amount(raw_bal)
        # 新光銀行明細由舊至新排列（序號 1 為最舊，最後一筆為最新餘額）
        if balance_after is not None:
            latest_balance = balance_after

        w_val = parse_decimal_amount(raw_w)
        d_val = parse_decimal_amount(raw_d)
        withdrawal = abs(w_val) if w_val is not None and w_val != 0 else Decimal("0")
        deposit = abs(d_val) if d_val is not None and d_val != 0 else Decimal("0")
        amount = deposit - withdrawal

        branch_code, counterparty_bank_code, counterparty_bank_name = _parse_agent_bank(raw_agent)
        remark, raw_counterparty_acct = _split_note_and_account(raw_note_acct)

        occ_key = (
            raw_date,
            raw_agent,
            raw_summary,
            raw_w,
            raw_d,
            raw_bal,
            normalize_text(raw_note_acct.replace("\n", " | ")),
        )
        occ = occ_counter.get(occ_key, 0)
        occ_counter[occ_key] = occ + 1
        dedup_hash = _compute_dedup_hash(
            raw_date=raw_date,
            raw_agent=raw_agent,
            raw_summary=raw_summary,
            raw_withdrawal=raw_w,
            raw_deposit=raw_d,
            raw_balance=raw_bal,
            raw_note_acct=normalize_text(raw_note_acct.replace("\n", " | ")),
            occurrence=occ,
        )

        # 對方帳號：純數字未滿 16 碼者於 dedup_hash 計算後左側補 0 至 16 碼；
        # 含 `*` 遮罩或非純數字代碼（如基金代碼）則保留銀行原始內容
        compact_acct = re.sub(r"\s+", "", raw_counterparty_acct)
        if _DIGITS_ONLY_RE.match(compact_acct):
            counterparty_account = pad_account_16(compact_acct)
        else:
            counterparty_account = compact_acct

        desc_for_cat = " ".join(
            part for part in (counterparty_bank_name, remark, raw_summary) if part
        ).strip()
        try:
            cat, _is_internal = classify_transaction(
                desc_for_cat,
                amount,
                tx_type=raw_summary,
                counterparty_account=counterparty_account,
            )
        except Exception:
            cat = CAT_UNCATEGORIZED
        cat = cat or CAT_UNCATEGORIZED

        raw_json = json.dumps(
            {
                "幣別": currency,
                "序號": raw_seq,
                "交易日": raw_date,
                "代理行": raw_agent,
                "摘要": raw_summary,
                "支出": raw_w,
                "存入": raw_d,
                "帳戶餘額": raw_bal,
                "備註/對方帳號": normalize_text(raw_note_acct.replace("\n", " | ")),
            },
            ensure_ascii=False,
        )

        parsed.append(
            {
                "tx_date": tx_date,
                "tx_datetime": tx_datetime,
                "summary": raw_summary,
                "reversal_mark": "",
                "withdrawal": str(withdrawal),
                "deposit": str(deposit),
                "amount": str(amount),
                "balance_after": None if balance_after is None else str(balance_after),
                "remark": remark,
                "memo": "",
                "counterparty_bank_code": counterparty_bank_code,
                "counterparty_bank_name": counterparty_bank_name,
                "counterparty_account": counterparty_account,
                "counterparty_name": "",
                "branch_code": branch_code,
                "check_no": "",
                "machine_bank_code": "",
                "machine_id": "",
                "fee": "0",
                "tx_seq": "",
                "category": cat,
                "is_internal_transfer": False,
                "raw_json": raw_json,
                "dedup_hash": dedup_hash,
            }
        )

    return parsed, latest_balance


def _split_select_option_value(value: str) -> tuple[str, str]:
    """解析 `#accountSelectForSearch` option value（如 `0000...` 或 `0000...USD`）。"""
    val = str(value or "").strip()
    m = re.match(r"^(\d+)([A-Z]{3})$", val)
    if m:
        return m.group(1), m.group(2)
    return val, "TWD"


def _stitch_captcha_images(data_uris: list[str], target_path: Path) -> bool:
    """將 4 張 base64 驗證碼小圖水平拼接為單張 PNG。"""
    raw_bytes_list: list[bytes] = []
    for uri in data_uris:
        if uri.startswith("data:image/") and "," in uri:
            raw_bytes_list.append(base64.b64decode(uri.split(",", 1)[1]))
    if not raw_bytes_list:
        return False

    from PIL import Image

    imgs = [Image.open(io.BytesIO(b)).convert("RGBA") for b in raw_bytes_list]
    gap = 4
    total_w = sum(im.width for im in imgs) + gap * (len(imgs) - 1)
    max_h = max(im.height for im in imgs)
    canvas = Image.new("RGBA", (total_w, max_h), (255, 255, 255, 255))
    x = 0
    for im in imgs:
        canvas.paste(im, (x, (max_h - im.height) // 2), im)
        x += im.width + gap
    canvas.convert("RGB").save(target_path, format="PNG")
    return True


class SkbankCrawler:
    """臺灣新光商業銀行（103）個人網路銀行 Selenium 唯讀爬蟲。"""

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
        """從 `#generalTab .imgVerify img` 擷取 4 張 base64 圖片並水平拼接，失敗則退回元素截圖。"""
        try:
            img_els = self.wait.until(
                EC.presence_of_all_elements_located(
                    (By.CSS_SELECTOR, "#generalTab .imgVerify img")
                )
            )
            data_uris = [(el.get_attribute("src") or "").strip() for el in img_els]
            if data_uris and _stitch_captcha_images(data_uris, target_path):
                return True
        except Exception:
            pass

        try:
            container = self.driver.find_element(By.CSS_SELECTOR, "#generalTab .imgVerify")
            container.screenshot(str(target_path))
            return True
        except Exception:
            return False

    def _login(self, id_no: str, user_id: str, password: str) -> None:
        self.driver.get(LOGIN_URL)
        id_input = self.wait.until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, "#nb_GeneralId"))
        )
        user_input = self.driver.find_element(
            By.CSS_SELECTOR, '#generalTab input[placeholder^="用戶代號"]'
        )
        pwd_input = self.driver.find_element(
            By.CSS_SELECTOR, '#generalTab input[placeholder^="理財密碼"]'
        )
        cap_input = self.driver.find_element(
            By.CSS_SELECTOR, "#generalTab div.verify input"
        )
        submit_btn = self.driver.find_element(
            By.CSS_SELECTOR, "#generalTab div.login__group > a.btn__login"
        )

        # 預先選擇快速登入至歸戶查詢，減少額外跳轉
        try:
            sel_el = self.driver.find_element(By.CSS_SELECTOR, "#generalTab .login__select select")
            Select(sel_el).select_by_value("/AccountQuery/QueryAcctSummary/")
        except Exception:
            pass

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
                title="新光銀行（103）圖形驗證碼",
                allow_manual_fallback=True,
            )
            if dialog_res.status == "cancelled":
                raise RuntimeError("使用者已取消驗證碼輸入。")
            if dialog_res.submitted:
                cap_input.clear()
                cap_input.send_keys(dialog_res.code)
                time.sleep(0.15)
                self.driver.execute_script("arguments[0].click();", submit_btn)
            else:
                print("[103] 已切換為瀏覽器手動模式，請在 Chrome 完成驗證碼輸入與登入...")
        finally:
            try:
                captcha_path.unlink(missing_ok=True)
            except Exception:
                pass

        # 等待登入成功後出現登出按鈕
        WebDriverWait(self.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "a.headerLogout"))
        )
        time.sleep(0.8)
        self._dismiss_overlays()

    def _dismiss_overlays(self, max_rounds: int = 5) -> int:
        """關閉登入後或查詢頁可能出現的蓋板視窗／公告彈窗（Fancybox / Modal / Alert）。"""
        closed = 0
        close_selectors = (
            (By.CSS_SELECTOR, "[data-fancybox-close]"),
            (By.CSS_SELECTOR, ".fancybox-close-small"),
            (By.CSS_SELECTOR, ".fancybox-button--close"),
            (By.CSS_SELECTOR, ".modal.in button.close"),
            (By.CSS_SELECTOR, ".modal.show button.close"),
            (By.CSS_SELECTOR, ".popup__close"),
        )
        confirm_xpath = (
            "//div[contains(@class,'fancybox') or contains(@class,'modal') "
            "or contains(@class,'popup') or contains(@class,'dialog') or contains(@class,'overlay')]"
            "//*[self::button or self::a]"
            "[normalize-space(.)='確定' or normalize-space(.)='確認' "
            "or normalize-space(.)='我知道了' or normalize-space(.)='關閉' "
            "or normalize-space(.)='略過' or normalize-space(.)='稍後再說']"
        )
        for _ in range(max_rounds):
            handled = False
            try:
                alert = self.driver.switch_to.alert
                alert.accept()
                closed += 1
                handled = True
                time.sleep(0.3)
                continue
            except Exception:
                pass

            for by, expr in close_selectors:
                try:
                    btns = [b for b in self.driver.find_elements(by, expr) if b.is_displayed()]
                    if btns:
                        self.driver.execute_script("arguments[0].click();", btns[-1])
                        closed += 1
                        handled = True
                        time.sleep(0.4)
                        break
                except Exception:
                    continue
            if handled:
                continue

            try:
                btns = [
                    b
                    for b in self.driver.find_elements(By.XPATH, confirm_xpath)
                    if b.is_displayed()
                ]
                if btns:
                    self.driver.execute_script("arguments[0].click();", btns[-1])
                    closed += 1
                    handled = True
                    time.sleep(0.4)
            except Exception:
                pass

            if not handled:
                break
        return closed

    def _logout_quietly(self) -> None:
        try:
            self._dismiss_overlays(max_rounds=2)
            logout_btns = self.driver.find_elements(By.CSS_SELECTOR, "a.headerLogout.btn.btn-primary")
            if not logout_btns:
                return
            self.driver.execute_script("arguments[0].click();", logout_btns[0])
            confirm_btn = WebDriverWait(self.driver, 6).until(
                EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, 'a.btn.btn-default.js-cancel[data-fancybox-close="true"]')
                )
            )
            confirm_btn.click()
            time.sleep(0.5)
        except Exception:
            pass

    def _expand_summary_section(self, target_id: str) -> None:
        try:
            header = self.driver.find_element(
                By.CSS_SELECTOR, f'div[data-target="#{target_id}"]'
            )
            if header.get_attribute("aria-expanded") != "true":
                self.driver.execute_script("arguments[0].click();", header)
                time.sleep(0.4)
        except Exception:
            pass

    def _navigate_to_detail(self) -> None:
        if "QueryAcctDetail" in (self.driver.current_url or ""):
            self._dismiss_overlays()
            return
        try:
            self.driver.get(DETAIL_URL)
            self.wait.until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "#accountSelectForSearch"))
            )
            time.sleep(0.5)
        except TimeoutException:
            # 退回選單點擊導覽
            menu_btn = self.wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//nav//a[contains(normalize-space(.), '臺/外幣交易明細查詢')]")
                )
            )
            self.driver.execute_script("arguments[0].click();", menu_btn)
            self.wait.until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "#accountSelectForSearch"))
            )
            time.sleep(0.5)
        self._dismiss_overlays()

    def _query_single_account(
        self,
        option_value: str,
        save_html_path: Path | None = None,
    ) -> list[dict[str, str]]:
        """切換帳號、點擊 `#6m`（近 6 個月）與查詢，等待明細表格或 MS05 錯誤通知。"""
        self._dismiss_overlays(max_rounds=3)
        select_el = self.wait.until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#accountSelectForSearch"))
        )
        Select(select_el).select_by_value(option_value)
        time.sleep(0.3)

        try:
            btn_6m = self.driver.find_element(By.ID, "6m")
            self.driver.execute_script("arguments[0].click();", btn_6m)
            time.sleep(0.3)
        except NoSuchElementException:
            pass

        query_btn = self.wait.until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#mainForm__queryAcctDetail a"))
        )
        self.driver.execute_script("arguments[0].click();", query_btn)
        time.sleep(0.6)

        WebDriverWait(self.driver, 20).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, "#searchResult table.sectionTable")
            or any(
                any(m in (el.text or "") for m in _EMPTY_MARKERS)
                for el in d.find_elements(By.CSS_SELECTOR, "div.notification.notification--error")
            )
        )

        # 若為錯誤通知（MS05）則直接回傳空清單
        for err_el in self.driver.find_elements(By.CSS_SELECTOR, "div.notification.notification--error"):
            if err_el.is_displayed() and any(m in (err_el.text or "") for m in _EMPTY_MARKERS):
                return []

        html = self.driver.page_source or ""
        if save_html_path is not None:
            out_file = save_html_path.with_stem(f"{save_html_path.stem}_{option_value[-6:]}")
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(html, encoding="utf-8")
        return parse_skbank_html_table(html)

    def sync_to_db(
        self,
        id_no: str,
        user_id: str,
        password: str,
        db_path: Path = DEFAULT_DB_PATH,
        manual_query: bool = False,
        save_html_path: Path | None = None,
        vault: Any | None = None,
        vault_key: bytes | None = None,
        vault_label: str = "default",
    ) -> dict[str, Any]:
        """登入新光銀行並將所有臺幣（及外幣）帳戶明細去重寫入 SQLite。"""
        init_db(db_path)
        conn = get_connection(db_path)
        sync_log_id = log_sync(
            conn,
            None,
            INST_NAME,
            "running",
            message="開始同步新光銀行明細",
        )
        conn.commit()
        try:
            self._login(id_no, user_id, password)
            total_parsed = 0
            total_inserted = 0
            total_skipped = 0
            synced_accounts: list[dict[str, Any]] = []

            try:
                self._navigate_to_detail()
                if manual_query:
                    batch_idx = 0
                    while True:
                        batch_idx += 1
                        input(
                            f"\n[103][手動模式 第 {batch_idx} 段] 請在 Chrome 瀏覽器手動選取帳號與日期區間並點擊「查詢」。\n"
                            "確認結果已顯示完成後，請按 Enter 開始擷取： "
                        )
                        select_el = self.driver.find_element(By.CSS_SELECTOR, "#accountSelectForSearch")
                        opt_val = Select(select_el).first_selected_option.get_attribute("value") or ""
                        acct_no, currency = _split_select_option_value(opt_val)
                        html = self.driver.page_source or ""
                        if save_html_path is not None:
                            out_file = save_html_path.with_stem(f"{save_html_path.stem}_{batch_idx}")
                            out_file.parent.mkdir(parents=True, exist_ok=True)
                            out_file.write_text(html, encoding="utf-8")
                        raw_rows = parse_skbank_html_table(html)
                        parsed, latest_balance = parse_skbank_rows(raw_rows, acct_no, currency=currency)
                        masked_no = mask_account_no(acct_no)
                        suffix = f" ({currency})" if currency != "TWD" else ""
                        if vault is not None and vault_key is not None and acct_no:
                            from core.vault import save_synced_bank_account_no

                            save_synced_bank_account_no(
                                vault,
                                vault_key,
                                INST_CODE,
                                acct_no,
                                account_label=vault_label,
                                masked_no=masked_no,
                                currency=currency,
                            )
                        account_id = ensure_bank_account(
                            conn,
                            inst_code=INST_CODE,
                            inst_name=INST_NAME,
                            masked_no=masked_no,
                            alias=f"新光銀行 {masked_no}{suffix}",
                            account_key_hash=compute_account_key_hash(INST_CODE, acct_no, currency=currency),
                            currency=currency,
                        )
                        inserted, skipped = insert_bank_transactions(
                            conn,
                            account_id=account_id,
                            rows=parsed,
                            latest_balance=latest_balance,
                            sync_log_id=sync_log_id,
                        )
                        total_parsed += len(parsed)
                        total_inserted += inserted
                        total_skipped += skipped
                        synced_accounts.append(
                            {
                                "masked_no": masked_no,
                                "currency": currency,
                                "parsed": len(parsed),
                                "inserted": inserted,
                                "skipped": skipped,
                            }
                        )
                        cont = input("是否繼續查詢下一段區間？（輸入 y 繼續，直接按 Enter 結束並寫入）： ").strip().lower()
                        if cont != "y":
                            break
                else:
                    # 自動展開總覽區塊備用，再於明細頁逐一查詢所有帳號選項
                    if "QueryAcctSummary" in (self.driver.current_url or ""):
                        self._expand_summary_section("taiwanDollarAccounts")
                        self._expand_summary_section("foreignExchangeAccounts")
                        self._navigate_to_detail()

                    select_el = self.wait.until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "#accountSelectForSearch"))
                    )
                    option_values = [
                        (opt.get_attribute("value") or "").strip()
                        for opt in Select(select_el).options
                        if (opt.get_attribute("value") or "").strip()
                    ]
                    for opt_val in option_values:
                        acct_no, currency = _split_select_option_value(opt_val)
                        # 目前交易表為單一幣別口徑；仍完整支援所有 TWD 帳戶，外幣若無資料會自動略過
                        raw_rows = self._query_single_account(opt_val, save_html_path=save_html_path)
                        parsed, latest_balance = parse_skbank_rows(raw_rows, acct_no, currency=currency)
                        if currency != "TWD" and not parsed:
                            continue
                        masked_no = mask_account_no(acct_no)
                        suffix = f" ({currency})" if currency != "TWD" else ""
                        if vault is not None and vault_key is not None and acct_no:
                            from core.vault import save_synced_bank_account_no

                            save_synced_bank_account_no(
                                vault,
                                vault_key,
                                INST_CODE,
                                acct_no,
                                account_label=vault_label,
                                masked_no=masked_no,
                                currency=currency,
                            )
                        account_id = ensure_bank_account(
                            conn,
                            inst_code=INST_CODE,
                            inst_name=INST_NAME,
                            masked_no=masked_no,
                            alias=f"新光銀行 {masked_no}{suffix}",
                            account_key_hash=compute_account_key_hash(INST_CODE, acct_no, currency=currency),
                            currency=currency,
                        )
                        inserted, skipped = insert_bank_transactions(
                            conn,
                            account_id=account_id,
                            rows=parsed,
                            latest_balance=latest_balance,
                            sync_log_id=sync_log_id,
                        )
                        total_parsed += len(parsed)
                        total_inserted += inserted
                        total_skipped += skipped
                        synced_accounts.append(
                            {
                                "masked_no": masked_no,
                                "currency": currency,
                                "parsed": len(parsed),
                                "inserted": inserted,
                                "skipped": skipped,
                            }
                        )
            finally:
                self._logout_quietly()

            msg = (
                f"共 {len(synced_accounts)} 個帳戶，新增 {total_inserted} 筆，"
                f"略過 {total_skipped} 筆（共解析 {total_parsed} 筆）"
            )
            update_sync_log(
                conn,
                sync_log_id,
                status="success",
                inserted_count=total_inserted,
                skipped_count=total_skipped,
                message=msg,
            )
            conn.commit()
            return {
                "status": "success",
                "accounts": synced_accounts,
                "parsed": total_parsed,
                "inserted": total_inserted,
                "skipped": total_skipped,
                "message": msg,
            }
        except Exception as exc:
            update_sync_log(conn, sync_log_id, status="error", message=str(exc))
            conn.commit()
            raise
        finally:
            conn.close()


def _load_vault_skbank_entries(vault_path: Path) -> list[dict[str, str]]:
    from core.vault import EncryptedVault

    if not vault_path.exists():
        raise RuntimeError("找不到 data/vault.db，請先於憑證保險箱設定新光銀行（103）憑證。")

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
    p = argparse.ArgumentParser(description="新光銀行（103）網路銀行唯讀同步爬蟲")
    p.add_argument("--db", default=None, help="SQLite 資料庫路徑（未指定時依正式／測試模式自動切換）")
    p.add_argument("--vault", default=str(Path("data") / "vault.db"), help="加密保險箱路徑")
    p.add_argument("--test", action="store_true", help="啟用全局測試模式（改寫入 data/bank_collector_test.db）")
    p.add_argument("--headless", action="store_true", help="使用無頭瀏覽器模式")
    p.add_argument(
        "--manual",
        action="store_true",
        help="進入明細頁後暫停，由使用者在瀏覽器手動選取帳號與日期區間並按查詢，再按 Enter 擷取",
    )
    p.add_argument(
        "--save-html",
        default=None,
        help="將擷取當下的 HTML 存至指定路徑（建議存於 output/ 以供離線校準，勿提交含個資之檔案）",
    )
    return p.parse_args()


def main() -> None:
    from core.db import TEST_DB_PATH, enable_test_mode, is_test_db_path, is_test_mode

    args = _parse_args()
    if args.manual and args.headless:
        print("[103] 錯誤：--manual 需要操作瀏覽器畫面，不可與 --headless 同時使用。")
        return
    if args.test:
        enable_test_mode()
    db_path = Path(args.db) if args.db else (TEST_DB_PATH if is_test_mode() else DEFAULT_DB_PATH)
    if is_test_mode() or is_test_db_path(db_path):
        print(f"[TEST MODE] 目前使用測試資料庫：{db_path}（不會異動正式資料）")

    entries = _load_vault_skbank_entries(Path(args.vault))
    if not entries:
        print("找不到完整的新光銀行（103）憑證，請先至保險箱設定身分證號碼、用戶代號與理財密碼。")
        return

    save_html_path = Path(args.save_html) if args.save_html else None
    for entry in entries:
        label = entry["label"]
        print(f"開始同步新光銀行 [{label}]（純查詢唯讀模式）...")
        crawler = SkbankCrawler(headless=args.headless)
        try:
            result = crawler.sync_to_db(
                id_no=entry["id_no"],
                user_id=entry["user_id"],
                password=entry["password"],
                db_path=db_path,
                manual_query=args.manual,
                save_html_path=save_html_path,
                vault=entry.get("vault"),
                vault_key=entry.get("vault_key"),
                vault_label=label,
            )
            print(f"[103] 同步完成 [{label}]：{result['message']}")
        finally:
            crawler.close()


if __name__ == "__main__":
    main()
