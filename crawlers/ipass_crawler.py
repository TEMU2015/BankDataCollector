"""一卡通（iPASS）交易紀錄查詢爬蟲（人工完成 reCAPTCHA 與送出）。"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from decimal import Decimal
from typing import Any

from selenium.common.exceptions import (
    ElementClickInterceptedException,
    TimeoutException,
)
from selenium.webdriver.chrome.webdriver import WebDriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from core.code_resolver import load_code_overrides, resolve_merchant_code
from core.normalizer import (
    TransactionRecord,
    classify_transaction,
    mask_card_no,
    normalize_text,
    parse_amount,
    parse_roc_or_iso_date,
)
from core.transit import parse_transit_info


class IPassCrawler:
    """iPASS 一卡通交易紀錄查詢爬蟲。

    由於查詢頁使用 Google Invisible reCAPTCHA，送出按鈕與驗證挑戰
    一律保留給使用者在瀏覽器中手動完成；結果頁會將完整明細寫入
    `window.rawArr`，可直接一次取回而不必翻頁。
    """

    IPASS_URL = "https://www.i-pass.com.tw/Inquire/Index"
    __CARD_ID_LOCATOR = (By.ID, "CardId")
    __IDL4_LOCATOR = (By.ID, "IDL4")
    __RADIO_7D_LOCATOR = (By.ID, "gridRadios1")
    __RADIO_1M_LOCATOR = (By.ID, "gridRadios2")
    __RADIO_3M_LOCATOR = (By.ID, "gridRadios3")
    __RADIO_CUSTOM_LOCATOR = (By.ID, "gridRadios4")
    __BEGIN_DATE_LOCATOR = (By.ID, "DateTimeBegin")
    __END_DATE_LOCATOR = (By.ID, "DateTimeEnd")
    __SEARCH_RESULT_LOCATOR = (By.ID, "Searchresult")

    def __init__(
        self,
        driver: WebDriver,
        card_no: str,
        id_last4: str = "",
        date_range: str = "93",
        begin_date: str | None = None,
        end_date: str | None = None,
    ) -> None:
        """保存 WebDriver 與查詢條件（未記名卡可將 id_last4 留空）。"""
        self.driver = driver
        self.card_no = re.sub(r"\s+", "", card_no or "")
        self.id_last4 = re.sub(r"\s+", "", id_last4 or "")
        self.masked_card_no = mask_card_no(self.card_no)
        self.date_range = date_range
        self.begin_date = begin_date
        self.end_date = end_date

    def _safe_click(self, locator: tuple[str, str], wait: WebDriverWait) -> bool:
        try:
            el = wait.until(EC.presence_of_element_located(locator))
            try:
                el.click()
            except ElementClickInterceptedException:
                self.driver.execute_script("arguments[0].click();", el)
            return True
        except TimeoutException:
            return False

    def _select_date_range(self, wait: WebDriverWait) -> None:
        """等待頁面 500ms 自動切換成近三個月後，再套用指定查詢區間。"""
        try:
            wait.until(
                lambda d: d.find_element(*self.__RADIO_3M_LOCATOR).is_selected()
            )
        except TimeoutException:
            time.sleep(0.7)

        if self.begin_date and self.end_date:
            if self._safe_click(self.__RADIO_CUSTOM_LOCATOR, wait):
                for locator, value in (
                    (self.__BEGIN_DATE_LOCATOR, self.begin_date),
                    (self.__END_DATE_LOCATOR, self.end_date),
                ):
                    el = wait.until(EC.presence_of_element_located(locator))
                    self.driver.execute_script(
                        "arguments[0].removeAttribute('readonly');"
                        "arguments[0].value = arguments[1];"
                        "arguments[0].dispatchEvent(new Event('change', {bubbles: true}));",
                        el,
                        value,
                    )
                print(f"已設定自訂查詢區間：{self.begin_date} ~ {self.end_date}。")
                return

        radio_map = {
            "7": (self.__RADIO_7D_LOCATOR, "近一週"),
            "31": (self.__RADIO_1M_LOCATOR, "近一個月"),
            "93": (self.__RADIO_3M_LOCATOR, "近三個月"),
        }
        locator, label = radio_map.get(self.date_range, (self.__RADIO_3M_LOCATOR, "近三個月"))
        if self._safe_click(locator, wait):
            print(f"已選擇查詢區間：{label}。")

    def login(self) -> bool:
        """開啟一卡通查詢頁、自動填寫表單，並等待使用者手動送出查詢與完成 reCAPTCHA。"""
        print(f"開啟網頁: {self.IPASS_URL}")
        self.driver.get(self.IPASS_URL)
        wait = WebDriverWait(self.driver, 15)
        try:
            wait.until(lambda d: d.execute_script("return document.readyState") == "complete")
        except TimeoutException:
            pass

        try:
            card_field = wait.until(EC.visibility_of_element_located(self.__CARD_ID_LOCATOR))
        except TimeoutException:
            print("無法找到一卡通卡號輸入框 (#CardId)。")
            return False

        card_field.clear()
        card_field.send_keys(self.card_no)
        print("一卡通卡號輸入完成。")

        self._select_date_range(wait)

        if self.id_last4:
            try:
                id_field = wait.until(EC.presence_of_element_located(self.__IDL4_LOCATOR))
                id_field.clear()
                id_field.send_keys(self.id_last4)
                print("證件末四碼輸入完成。")
            except TimeoutException:
                print("無法找到證件末四碼輸入框 (#IDL4)，請在瀏覽器手動補填。")

        print("\n[需要人工操作]")
        print("請在開啟的 Chrome 視窗中點擊「送出」，並視情況完成 Google reCAPTCHA 驗證。")
        print("等待查詢結果頁載入中（最多 180 秒）...")

        try:
            WebDriverWait(self.driver, 180).until(self._is_result_page_ready)
        except TimeoutException:
            print("等待一卡通查詢結果頁逾時，請確認是否已成功送出查詢。")
            return False

        print("已偵測到一卡通查詢結果頁。")
        return True

    def _is_result_page_ready(self, driver: WebDriver) -> bool:
        current_url = (driver.current_url or "").lower()
        if "/inquire/index" in current_url:
            return False
        has_raw_arr = driver.execute_script(
            "return Array.isArray(window.rawArr);"
        )
        if has_raw_arr:
            return True
        return bool(driver.find_elements(*self.__SEARCH_RESULT_LOCATOR))

    @staticmethod
    def _extract_abs_int(text: str) -> Decimal:
        cleaned = re.sub(r"<[^>]+>", "", str(text or ""))
        match = re.search(r"\d+", cleaned.replace(",", ""))
        return Decimal(match.group(0)) if match else Decimal("0")

    @staticmethod
    def parse_raw_arr_from_html(html: str) -> list[list[str]]:
        """離線測試用：從結果頁 HTML 的 `rawArr.push([...]);` 片段取出原始列。"""
        rows: list[list[str]] = []
        pattern = re.compile(r"rawArr\.push\(\s*\[(.*?)\]\s*\)\s*;", re.DOTALL)
        item_pattern = re.compile(r"'((?:\\'|[^'])*)'")
        for match in pattern.finditer(html):
            items = [m.group(1).replace("\\'", "'") for m in item_pattern.finditer(match.group(1))]
            if len(items) >= 12:
                rows.append(items)
        return rows

    def convert_raw_rows(
        self, raw_rows: list[list[Any]]
    ) -> tuple[list[TransactionRecord], Decimal | None, list[dict[str, Any]]]:
        """將一卡通 `rawArr` 陣列轉換為標準化 TransactionRecord 清單。"""
        if not raw_rows:
            return [], None, []

        account_key = f"IPASS:{self.masked_card_no}"
        code_tables = load_code_overrides()
        occurrences: Counter[tuple[str, str, str, str, str]] = Counter()
        records: list[TransactionRecord] = []
        parsed_dicts: list[dict[str, Any]] = []
        latest_balance: Decimal | None = None

        for row in raw_rows:
            if not isinstance(row, (list, tuple)) or len(row) < 12:
                continue

            seq = normalize_text(str(row[0]))
            raw_time = normalize_text(str(row[1]))
            tx_type = normalize_text(str(row[2]))
            raw_place = normalize_text(str(row[3]))
            raw_amt_html = str(row[4] or "")
            raw_balance = normalize_text(str(row[5]))
            welfare_used = normalize_text(str(row[6]))
            welfare_balance = normalize_text(str(row[7]))
            domain_code = normalize_text(str(row[8]))
            domain_name = normalize_text(str(row[9]))
            direction = normalize_text(str(row[10]))
            abs_amt_str = normalize_text(str(row[11]))

            payback_detail: list[Any] = []
            if len(row) > 12 and row[12]:
                raw_payback = str(row[12]).strip()
                try:
                    decoded = json.loads(raw_payback)
                    if isinstance(decoded, list):
                        payback_detail = decoded
                except json.JSONDecodeError:
                    payback_detail = []

            tx_datetime = parse_roc_or_iso_date(raw_time)
            abs_amount = (
                parse_amount(abs_amt_str)
                if re.fullmatch(r"\d+(?:\.\d+)?", abs_amt_str)
                else self._extract_abs_int(raw_amt_html)
            )
            if direction == "加值" or (direction == "" and "+" in raw_amt_html):
                amount = abs(abs_amount)
            else:
                amount = -abs(abs_amount)

            balance_after = parse_amount(raw_balance) if raw_balance else None
            if latest_balance is None and balance_after is not None:
                latest_balance = balance_after

            merchant_name, detected_code = resolve_merchant_code(
                raw_place or tx_type or "一卡通交易",
                code_tables=code_tables,
            )
            category, is_internal = classify_transaction(
                merchant_name,
                amount,
                tx_type,
            )

            occ_key = (
                tx_datetime,
                tx_type,
                str(amount),
                raw_place,
                "" if balance_after is None else str(balance_after),
            )
            occ_idx = occurrences[occ_key]
            occurrences[occ_key] += 1

            transit_info = parse_transit_info(raw_place or merchant_name, tx_type, domain_name)
            extra: dict[str, Any] = {
                "seq": seq,
                "domain_code": domain_code,
                "domain_name": domain_name,
                "direction": direction,
                "welfare_used": welfare_used,
                "welfare_balance": welfare_balance,
                "payback_detail": payback_detail,
            }
            if transit_info.is_transit:
                extra["transit_operator"] = transit_info.operator
                extra["transit_route_station"] = transit_info.route_station
            if detected_code:
                extra["station_or_store_code"] = detected_code

            record = TransactionRecord(
                account_key=account_key,
                tx_datetime=tx_datetime,
                tx_type=tx_type or ("加值" if amount > 0 else "扣款"),
                amount=amount,
                raw_description=f"{raw_time} | {tx_type} | {raw_place} | {domain_name}",
                merchant_name=merchant_name,
                balance_after=balance_after,
                location=raw_place,
                category=category,
                is_internal_transfer=is_internal,
                extra=extra,
            ).with_dedup_hash(occurrence_index=occ_idx)
            records.append(record)
            parsed_dicts.append(
                {
                    "seq": seq,
                    "tx_datetime": tx_datetime,
                    "tx_type": tx_type,
                    "location": raw_place,
                    "amount": str(amount),
                    "balance_after": "" if balance_after is None else str(balance_after),
                    "domain_name": domain_name,
                    "direction": direction,
                }
            )

        return records, latest_balance, parsed_dicts

    def fetch_transactions(
        self, timeout_seconds: int = 15
    ) -> tuple[list[TransactionRecord], Decimal | None, list[dict[str, Any]]]:
        """直接從結果頁的 `window.rawArr` 一次讀取所有交易明細（免翻頁）。"""
        wait = WebDriverWait(self.driver, timeout_seconds)
        try:
            wait.until(lambda d: d.execute_script("return Array.isArray(window.rawArr);"))
        except TimeoutException:
            print("未偵測到一卡通 rawArr 資料陣列，可能查無明細或網頁改版。")
            return [], None, []

        raw_rows = self.driver.execute_script("return window.rawArr || [];")
        if not isinstance(raw_rows, list) or not raw_rows:
            print("一卡通查詢完成，但目前區間查無交易明細。")
            return [], None, []

        records, latest_balance, parsed_dicts = self.convert_raw_rows(raw_rows)
        print(f"成功從 rawArr 解析 {len(records)} 筆一卡通交易明細。")
        return records, latest_balance, parsed_dicts
