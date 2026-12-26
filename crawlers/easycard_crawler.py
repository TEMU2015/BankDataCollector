"""悠遊卡（EasyCard）交易紀錄查詢爬蟲（人工完成圖形驗證碼與送出）。"""

from __future__ import annotations

import re
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from selenium.common.exceptions import (
    ElementClickInterceptedException,
    StaleElementReferenceException,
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
from crawlers.captcha_dialog import prompt_captcha_code


class EasyCardCrawler:
    """EasyCard 悠遊卡歷史交易紀錄查詢爬蟲。

    由於查詢頁使用圖形驗證碼，驗證碼輸入透過 captcha_dialog 保留給使用者人工確認，
    亦可在取消後直接於開啟的 Chrome 視窗中手動輸入與送出查詢。
    """

    EASYCARD_URL = "https://ezweb.easycard.com.tw/search/CardSearch.php"
    __CARD_ID_LOCATOR = (By.ID, "cardIdInput")
    __BIRTHDAY_LOCATOR = (By.ID, "birthdayInput")
    __RADIO_1W_LOCATOR = (By.ID, "date1w")
    __RADIO_1M_LOCATOR = (By.ID, "date1m")
    __RADIO_3M_LOCATOR = (By.ID, "date3m")
    __RADIO_CUSTOM_LOCATOR = (By.ID, "date1y")
    __START_DATE_LOCATOR = (By.ID, "START_DATE")
    __END_DATE_LOCATOR = (By.ID, "END_DATE")
    __CAPTCHA_IMG_LOCATOR = (By.ID, "imgcode")
    __CAPTCHA_INPUT_LOCATOR = (By.ID, "checkword")
    __SEARCH_BUTTON_LOCATOR = (By.ID, "btnSearch")
    __PGH_LOCATOR = (By.ID, "pgh")
    __RESULT_ROWS_LOCATOR = (By.CSS_SELECTOR, "div[id^='pg'] table.tbl_product tbody tr")
    __BTN_NEXT_PAGE_LOCATOR = (By.ID, "btnNextPage")
    __THIS_PAGE_LOCATOR = (By.ID, "thisPage")

    _POSITIVE_TX_TYPES = ("加值", "自動加值", "退貨", "退款", "儲值", "調整")

    def __init__(
        self,
        driver: WebDriver,
        card_no: str,
        birthday: str = "",
        date_range: str = "date3m",
        begin_date: str | None = None,
        end_date: str | None = None,
    ) -> None:
        """保存 WebDriver 與查詢條件（非記名卡可將 birthday 留空）。"""
        self.driver = driver
        self.card_no = re.sub(r"\D+", "", card_no or "")
        self.birthday = re.sub(r"\D+", "", birthday or "")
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
        if self.begin_date and self.end_date:
            if self._safe_click(self.__RADIO_CUSTOM_LOCATOR, wait):
                for locator, value in (
                    (self.__START_DATE_LOCATOR, self.begin_date),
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
            "date1w": (self.__RADIO_1W_LOCATOR, "近一週"),
            "7": (self.__RADIO_1W_LOCATOR, "近一週"),
            "date1m": (self.__RADIO_1M_LOCATOR, "近一個月"),
            "31": (self.__RADIO_1M_LOCATOR, "近一個月"),
            "date3m": (self.__RADIO_3M_LOCATOR, "近三個月"),
            "93": (self.__RADIO_3M_LOCATOR, "近三個月"),
        }
        locator, label = radio_map.get(self.date_range, (self.__RADIO_3M_LOCATOR, "近三個月"))
        if self._safe_click(locator, wait):
            print(f"已選擇查詢區間：{label}。")

    def save_captcha_image(self, output_path: Path | None = None) -> Path | None:
        """等待悠遊卡驗證碼圖片載入完成後，截圖至暫存檔供人工確認視窗顯示。"""
        target = output_path or (Path("data") / "easycard_captcha.png")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            img_el = WebDriverWait(self.driver, 15).until(
                EC.visibility_of_element_located(self.__CAPTCHA_IMG_LOCATOR)
            )
            WebDriverWait(self.driver, 10).until(
                lambda d: d.execute_script(
                    "return arguments[0].complete && arguments[0].naturalWidth > 0;",
                    img_el,
                )
            )
            img_el.screenshot(str(target))
            return target
        except TimeoutException:
            print("無法找到或載入悠遊卡驗證碼圖片 (#imgcode)，請改在瀏覽器查看並手動輸入。")
            return None
        except Exception as exc:
            print(f"截取悠遊卡驗證碼圖片失敗（{exc}），請改在瀏覽器查看。")
            return None

    def prompt_for_captcha(self) -> bool:
        """呼叫 captcha_dialog 顯示人工驗證碼輸入視窗，回傳是否已由對話框填回。"""
        screenshot_path = self.save_captcha_image()
        try:
            captcha_code = ""
            if screenshot_path and screenshot_path.exists():
                try:
                    dialog_result = prompt_captcha_code(
                        screenshot_path,
                        title="EasyCard 悠遊卡驗證碼人工確認",
                        hint_text="提示：Enter 送出｜Esc 取消｜可改在瀏覽器手動輸入",
                    )
                    captcha_code = dialog_result.code if dialog_result.submitted else ""
                except Exception as exc:
                    print(f"無法開啟 Tkinter 驗證視窗（{exc}），改用終端機輸入。")
                    captcha_code = input(
                        "請查看瀏覽器驗證碼後輸入並按 Enter（留白則改在瀏覽器手動輸入）："
                    ).strip()
            else:
                captcha_code = input(
                    "請在瀏覽器查看驗證碼後輸入並按 Enter（留白則改在瀏覽器手動輸入）："
                ).strip()

            if not captcha_code:
                print("未透過視窗輸入驗證碼，保留瀏覽器欄位供手動輸入並送出查詢。")
                return False

            try:
                captcha_field = WebDriverWait(self.driver, 15).until(
                    EC.presence_of_element_located(self.__CAPTCHA_INPUT_LOCATOR)
                )
            except TimeoutException:
                print("無法找到驗證碼輸入框 (#checkword)，請在瀏覽器中手動輸入。")
                return False

            captcha_field.clear()
            captcha_field.send_keys(captcha_code)
            print("驗證碼已填入。")
            return True
        finally:
            if screenshot_path and screenshot_path.exists():
                screenshot_path.unlink(missing_ok=True)

    def login(self) -> bool:
        """開啟悠遊卡查詢頁、自動填寫表單，透過 captcha_dialog 人工輸入驗證碼後查詢。"""
        print(f"開啟網頁: {self.EASYCARD_URL}")
        self.driver.get(self.EASYCARD_URL)
        wait = WebDriverWait(self.driver, 15)
        try:
            wait.until(lambda d: d.execute_script("return document.readyState") == "complete")
        except TimeoutException:
            pass

        try:
            card_field = wait.until(EC.visibility_of_element_located(self.__CARD_ID_LOCATOR))
        except TimeoutException:
            print("無法找到悠遊卡卡號輸入框 (#cardIdInput)。")
            return False

        card_field.clear()
        card_field.send_keys(self.card_no)
        print("悠遊卡卡號輸入完成。")

        if self.birthday:
            try:
                birthday_field = wait.until(EC.presence_of_element_located(self.__BIRTHDAY_LOCATOR))
                birthday_field.clear()
                birthday_field.send_keys(self.birthday)
                print("生日（MMDD）輸入完成。")
            except TimeoutException:
                print("無法找到生日輸入框 (#birthdayInput)，請在瀏覽器手動補填。")

        self._select_date_range(wait)

        filled_via_dialog = self.prompt_for_captcha()
        if filled_via_dialog:
            self._safe_click(self.__SEARCH_BUTTON_LOCATOR, wait)
            print("已送出查詢，等待結果載入中...")
        else:
            print("\n[需要人工操作]")
            print("請在開啟的 Chrome 視窗中手動輸入圖形驗證碼，並點擊查詢按鈕。")
            print("等待查詢結果載入中（最多 180 秒）...")

        try:
            WebDriverWait(self.driver, 180).until(self._is_result_page_ready)
        except TimeoutException:
            print("等待悠遊卡查詢結果逾時，請確認驗證碼與查詢是否成功送出。")
            return False

        print("已偵測到悠遊卡查詢結果。")
        return True

    def _is_result_page_ready(self, driver: WebDriver) -> bool:
        if driver.find_elements(*self.__RESULT_ROWS_LOCATOR):
            return True
        if driver.find_elements(*self.__PGH_LOCATOR):
            return True
        body_text = driver.execute_script(
            "return (document.body && document.body.innerText) || '';"
        )
        return any(k in body_text for k in ("查無", "無交易紀錄", "交易紀錄 （"))

    def _read_current_page_rows(self) -> list[list[str]]:
        rows: list[list[str]] = []
        elements = self.driver.find_elements(*self.__RESULT_ROWS_LOCATOR)
        for tr in elements:
            try:
                if not tr.is_displayed():
                    continue
                tds = tr.find_elements(By.TAG_NAME, "td")
                if len(tds) >= 10:
                    rows.append([normalize_text(td.text) for td in tds[:10]])
            except StaleElementReferenceException:
                continue
        return rows

    def _get_pagination_info(self) -> tuple[int, int]:
        """讀取當前頁碼與總頁數（例如 `1 / 共 3 頁`）。"""
        current_page = 1
        total_pages = 1
        try:
            page_inputs = self.driver.find_elements(*self.__THIS_PAGE_LOCATOR)
            if page_inputs:
                val = (page_inputs[0].get_attribute("value") or "").strip()
                if val.isdigit():
                    current_page = int(val)
        except Exception:
            pass

        try:
            body_text = self.driver.execute_script(
                "return (document.body && document.body.innerText) || '';"
            )
            match = re.search(r"共\s*(\d+)\s*頁", body_text)
            if match:
                total_pages = max(1, int(match.group(1)))
        except Exception:
            pass

        return current_page, total_pages

    def convert_raw_rows(
        self, raw_rows: list[list[str]]
    ) -> tuple[list[TransactionRecord], Decimal | None, list[dict[str, Any]]]:
        """將悠遊卡結果表格列轉換為標準化 TransactionRecord 清單。"""
        if not raw_rows:
            return [], None, []

        account_key = f"EASYCARD:{self.masked_card_no}"
        code_tables = load_code_overrides()
        occurrences: Counter[tuple[str, str, str, str, str, str]] = Counter()
        records: list[TransactionRecord] = []
        parsed_dicts: list[dict[str, Any]] = []
        latest_balance: Decimal | None = None

        for row in raw_rows:
            if not isinstance(row, (list, tuple)) or len(row) < 10:
                continue

            raw_time = normalize_text(str(row[0]))
            tx_type = normalize_text(str(row[1]))
            raw_place = normalize_text(str(row[2]))
            raw_amount = normalize_text(str(row[3]))
            raw_balance = normalize_text(str(row[4]))
            welfare_discount = normalize_text(str(row[5]))
            reward_points = normalize_text(str(row[6]))
            cumulative_count = normalize_text(str(row[7]))
            cumulative_amount = normalize_text(str(row[8]))
            raw_provider = normalize_text(str(row[9]))

            if not raw_time:
                continue

            tx_datetime = parse_roc_or_iso_date(raw_time)
            abs_amount = abs(parse_amount(raw_amount)) if raw_amount else Decimal("0")
            if tx_type in self._POSITIVE_TX_TYPES:
                amount = abs_amount
            else:
                amount = -abs_amount

            balance_after = parse_amount(raw_balance) if raw_balance else None
            if latest_balance is None and balance_after is not None:
                latest_balance = balance_after

            merchant_source = raw_place or raw_provider or tx_type or "悠遊卡交易"
            merchant_name, detected_code = resolve_merchant_code(
                merchant_source,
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
                raw_provider,
                "" if balance_after is None else str(balance_after),
            )
            occ_idx = occurrences[occ_key]
            occurrences[occ_key] += 1

            transit_target = raw_provider if "-" in raw_provider else (raw_place or merchant_name)
            transit_info = parse_transit_info(transit_target, tx_type, raw_provider)
            extra: dict[str, Any] = {
                "provider": raw_provider,
                "welfare_discount": welfare_discount,
                "reward_points": reward_points,
                "cumulative_count": cumulative_count,
                "cumulative_amount": cumulative_amount,
            }
            if transit_info.is_transit:
                extra["transit_operator"] = transit_info.operator
                extra["transit_route_station"] = transit_info.route_station
                if re.search(r"客運|公車|巨業交通", transit_info.operator) and transit_info.route_station:
                    extra["bus_route"] = transit_info.route_station
            if detected_code:
                extra["station_or_store_code"] = detected_code

            record = TransactionRecord(
                account_key=account_key,
                tx_datetime=tx_datetime,
                tx_type=tx_type or ("加值" if amount > 0 else "扣款"),
                amount=amount,
                raw_description=f"{raw_time} | {tx_type} | {raw_place} | {raw_provider}",
                merchant_name=merchant_name,
                balance_after=balance_after,
                location=raw_place or raw_provider,
                category=category,
                is_internal_transfer=is_internal,
                extra=extra,
            ).with_dedup_hash(occurrence_index=occ_idx)
            records.append(record)
            parsed_dicts.append(
                {
                    "tx_datetime": tx_datetime,
                    "tx_type": tx_type,
                    "location": raw_place,
                    "amount": str(amount),
                    "balance_after": "" if balance_after is None else str(balance_after),
                    "provider": raw_provider,
                }
            )

        return records, latest_balance, parsed_dicts

    def fetch_transactions(
        self, timeout_seconds: int = 15
    ) -> tuple[list[TransactionRecord], Decimal | None, list[dict[str, Any]]]:
        """讀取悠遊卡結果頁所有分頁的交易明細。"""
        wait = WebDriverWait(self.driver, timeout_seconds)
        try:
            wait.until(lambda d: bool(d.find_elements(*self.__RESULT_ROWS_LOCATOR)))
        except TimeoutException:
            print("悠遊卡查詢完成，但目前區間查無交易明細。")
            return [], None, []

        all_raw_rows: list[list[str]] = []
        visited_pages: set[int] = set()
        max_pages = 50

        for _ in range(max_pages):
            current_page, total_pages = self._get_pagination_info()
            if current_page in visited_pages:
                break
            visited_pages.add(current_page)

            page_rows = self._read_current_page_rows()
            all_raw_rows.extend(page_rows)
            print(f"已讀取第 {current_page} / {total_pages} 頁，取得 {len(page_rows)} 筆明細。")

            if current_page >= total_pages:
                break

            next_btns = self.driver.find_elements(*self.__BTN_NEXT_PAGE_LOCATOR)
            if not next_btns:
                break
            next_btn = next_btns[0]
            if not next_btn.is_enabled() or next_btn.get_attribute("disabled"):
                break

            prev_first_row = page_rows[0] if page_rows else None
            try:
                next_btn.click()
            except ElementClickInterceptedException:
                self.driver.execute_script("arguments[0].click();", next_btn)

            try:
                WebDriverWait(self.driver, 10).until(
                    lambda d: (
                        self._get_pagination_info()[0] != current_page
                        or (
                            self._read_current_page_rows()
                            and self._read_current_page_rows()[0] != prev_first_row
                        )
                    )
                )
            except TimeoutException:
                time.sleep(0.5)
                break

        if not all_raw_rows:
            print("悠遊卡查詢完成，但目前區間查無交易明細。")
            return [], None, []

        records, latest_balance, parsed_dicts = self.convert_raw_rows(all_raw_rows)
        print(f"成功解析 {len(records)} 筆悠遊卡交易明細。")
        return records, latest_balance, parsed_dicts
