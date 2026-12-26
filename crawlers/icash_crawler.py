import base64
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
from crawlers.captcha_dialog import prompt_captcha_code


class IcashCrawler:
    ICASH_URL = "https://www.icash.com.tw/CardQuery/CardHistory"
    __CARDNO_LOCATOR = (By.ID, "cardNo")
    __ID_LOCATOR = (By.ID, "twid")
    __PERIOD_3M_LOCATOR = (By.CSS_SELECTOR, "input[type='radio'][name='period'][value='3']")
    __CAPTCHA_IMAGE_LOCATOR = (By.ID, "CardHistoryCaptcha_CaptchaImage")
    __CAPTCHA_INPUT_LOCATOR = (By.NAME, "CaptchaCode")
    __SUBMIT_BUTTON_LOCATOR = (By.CSS_SELECTOR, "input[type='submit'][value='開始查詢']")
    __RESULT_TABLE_LOCATOR = (By.TAG_NAME, "table")

    def __init__(self, driver: WebDriver, card_no: str, id_no: str):
        """保存 WebDriver 與查詢頁需要的卡片資料。"""
        self.driver = driver
        self.card_no = card_no
        self.id_no = id_no
        self.masked_card_no = mask_card_no(card_no)

    def save_captcha_image(self, output_path: str = "captcha.png") -> Path | None:
        """從已載入的驗證碼圖片取出原始 PNG 供使用者人工辨識，不觸發頁面捲動或縮放。"""
        wait = WebDriverWait(self.driver, 15)
        screenshot_path = Path(output_path).resolve()

        for attempt in range(3):
            try:
                captcha_image = wait.until(
                    EC.visibility_of_element_located(self.__CAPTCHA_IMAGE_LOCATOR)
                )
                wait.until(
                    lambda d: d.execute_script(
                        "const el = document.getElementById('CardHistoryCaptcha_CaptchaImage');"
                        "return Boolean(el && el.complete && el.naturalWidth > 0);"
                    )
                )
                # 優先透過同源 canvas 直接讀出原始 PNG，避免 ChromeDriver element.screenshot()
                # 在 Windows High-DPI 下捲動並裁切視窗畫面（右側變空白）。
                data_url = self.driver.execute_script(
                    """
                    const img = document.getElementById('CardHistoryCaptcha_CaptchaImage');
                    if (!img || !img.complete || img.naturalWidth === 0) return null;
                    const canvas = document.createElement('canvas');
                    canvas.width = img.naturalWidth;
                    canvas.height = img.naturalHeight;
                    canvas.getContext('2d').drawImage(img, 0, 0);
                    return canvas.toDataURL('image/png');
                    """
                )
                if isinstance(data_url, str) and data_url.startswith("data:image/png;base64,"):
                    screenshot_path.write_bytes(base64.b64decode(data_url.split(",", 1)[1]))
                    print(f"驗證碼圖片已保存（未捲動或裁切畫面）：{screenshot_path}")
                    return screenshot_path

                captcha_image.screenshot(str(screenshot_path))
                print(f"驗證碼圖片已截圖保存：{screenshot_path}")
                return screenshot_path
            except StaleElementReferenceException:
                if attempt < 2:
                    time.sleep(0.5)
                    continue
                print("驗證碼圖片元素持續更新中，請直接在瀏覽器查看並手動輸入。")
                return None
            except TimeoutException:
                print("無法找到驗證碼圖片，請直接在瀏覽器中查看並手動輸入。")
                return None
        return None

    def prompt_for_captcha(self) -> None:
        """顯示單一驗證視窗（或退回終端機提示），並把人工輸入的驗證碼填回網頁。"""
        screenshot_path = self.save_captcha_image()
        try:
            captcha_code = ""
            if screenshot_path and screenshot_path.exists():
                try:
                    dialog_result = prompt_captcha_code(
                        screenshot_path,
                        title="icash 2.0 驗證碼人工確認",
                        hint_text="提示：Enter 送出｜Esc 取消｜可改在瀏覽器手動輸入",
                    )
                    captcha_code = dialog_result.code if dialog_result.submitted else ""
                except Exception as exc:
                    print(f"無法開啟 Tkinter 驗證視窗（{exc}），改用終端機輸入。")
                    captcha_code = input(
                        "請查看 captcha.png 或瀏覽器畫面，輸入驗證碼後按 Enter（留白則改在瀏覽器手動輸入）："
                    ).strip()
            else:
                captcha_code = input(
                    "請在瀏覽器查看驗證碼後輸入並按 Enter（留白則改在瀏覽器手動輸入）："
                ).strip()

            if not captcha_code:
                print("未輸入驗證碼，保留瀏覽器欄位供手動填寫。")
                input("請在瀏覽器中手動輸入驗證碼，完成後回到終端機按 Enter 繼續送出。")
                return

            try:
                captcha_field = WebDriverWait(self.driver, 15).until(
                    EC.presence_of_element_located(self.__CAPTCHA_INPUT_LOCATOR)
                )
            except TimeoutException:
                print("無法找到驗證碼輸入框，請在瀏覽器中手動輸入。")
                input("完成後回到終端機按 Enter 繼續送出。")
                return

            captcha_field.clear()
            captcha_field.send_keys(captcha_code)
            print("驗證碼已填入。")
        finally:
            if screenshot_path and screenshot_path.exists():
                screenshot_path.unlink(missing_ok=True)

    def login(self) -> bool:
        """填入 icash 查詢頁資料，保留人工驗證碼輸入並點擊查詢。"""
        print(f"開啟網頁: {self.ICASH_URL}")
        self.driver.get(self.ICASH_URL)
        wait = WebDriverWait(self.driver, 15)
        try:
            wait.until(lambda d: d.execute_script("return document.readyState") == "complete")
        except TimeoutException:
            pass

        try:
            card_no_field = wait.until(
                EC.visibility_of_element_located(self.__CARDNO_LOCATOR)
            )
        except TimeoutException:
            print("無法找到卡號輸入框。可能需要手動檢查網頁元素 ID 或 XPath。")
            return False

        card_no_field.clear()
        card_no_field.send_keys(self.card_no)
        print("卡號輸入完成。")

        try:
            id_no_field = wait.until(EC.presence_of_element_located(self.__ID_LOCATOR))
        except TimeoutException:
            print("無法找到身分證字號輸入框。可能需要手動檢查網頁元素 ID 或 XPath。")
            return False

        id_no_field.clear()
        id_no_field.send_keys(self.id_no)
        print("身分證字號輸入完成。")

        # 選擇「3個月內之紀錄」（value="3"，id="時間區間_2"），不調整視窗大小或縮放比例。
        try:
            period_3m = wait.until(EC.presence_of_element_located(self.__PERIOD_3M_LOCATOR))
            if not period_3m.is_selected():
                try:
                    period_3m.click()
                except ElementClickInterceptedException:
                    self.driver.execute_script("arguments[0].click();", period_3m)
            print("已選擇查詢區間：3個月內之紀錄。")
        except TimeoutException:
            print("無法找到「3個月內之紀錄」選項，保留網頁預設區間。")

        # 驗證碼是網站用來確認真人操作的安全機制，因此只輔助截圖並保留人工輸入。
        self.prompt_for_captcha()

        try:
            login_button = wait.until(
                EC.element_to_be_clickable(self.__SUBMIT_BUTTON_LOCATOR)
            )
        except TimeoutException:
            print("無法找到登入按鈕或無法點擊。可能需要手動檢查網頁元素。")
            return False

        try:
            login_button.click()
        except ElementClickInterceptedException:
            self.driver.execute_script("arguments[0].click();", login_button)
        print("查詢按鈕已點擊。")
        return True

    @staticmethod
    def _pick_column(row_map: dict[str, str], candidates: tuple[str, ...]) -> str:
        for key, value in row_map.items():
            for cand in candidates:
                if cand in key:
                    return value
        return ""

    def fetch_transactions(
        self, timeout_seconds: int = 15
    ) -> tuple[list[TransactionRecord], Decimal | None, list[dict[str, Any]]]:
        """查詢送出後解析結果表格，轉換為標準化交易明細與最新餘額。"""
        wait = WebDriverWait(self.driver, timeout_seconds)
        try:
            tables = wait.until(
                lambda d: d.find_elements(*self.__RESULT_TABLE_LOCATOR)
            )
        except TimeoutException:
            print("未偵測到查詢結果表格，可能驗證碼錯誤或查無明細。")
            return [], None, []

        raw_rows: list[dict[str, Any]] = []
        headers: list[str] = []

        for table in tables:
            trs = table.find_elements(By.TAG_NAME, "tr")
            if len(trs) < 2:
                continue
            ths = [normalize_text(el.text) for el in trs[0].find_elements(By.TAG_NAME, "th")]
            if not ths:
                ths = [normalize_text(el.text) for el in trs[0].find_elements(By.TAG_NAME, "td")]
            if not any(("日期" in h or "時間" in h or "金額" in h) for h in ths):
                continue

            headers = ths
            for tr in trs[1:]:
                cells = [normalize_text(el.text) for el in tr.find_elements(By.TAG_NAME, "td")]
                if not cells or len(cells) < 2:
                    continue
                row_map = {
                    headers[i] if i < len(headers) else f"col_{i}": cells[i]
                    for i in range(len(cells))
                }
                raw_rows.append(row_map)
            if raw_rows:
                break

        if not raw_rows:
            print("查詢完成，但未能解析出交易明細列（可能查無資料或網頁表格改版）。")
            return [], None, []

        account_key = f"ICASH:{self.masked_card_no}"
        code_tables = load_code_overrides()
        occurrences: Counter[tuple[str, str, str, str]] = Counter()
        records: list[TransactionRecord] = []
        latest_balance: Decimal | None = None

        for row in raw_rows:
            raw_date = self._pick_column(row, ("交易日期", "交易時間", "日期", "時間"))
            raw_type = self._pick_column(row, ("交易類別", "交易類型", "類別", "項目"))
            raw_merchant = self._pick_column(row, ("特店", "商店", "商家", "地點", "說明", "摘要"))
            raw_location = self._pick_column(row, ("地點", "門市", "站名"))
            raw_amount = self._pick_column(row, ("交易金額", "扣款金額", "金額"))
            raw_balance = self._pick_column(row, ("儲值後餘額", "交易後餘額", "餘額"))

            tx_datetime = parse_roc_or_iso_date(raw_date)
            amount = parse_amount(raw_amount)
            # 若頁面把扣款寫成正數且交易類別不是加值／退貨，預設視為支出（負數）
            if amount > 0 and not any(k in raw_type for k in ("加值", "退貨", "退款", "儲值")):
                amount = -amount

            balance_after = parse_amount(raw_balance) if raw_balance else None
            if latest_balance is None and balance_after is not None:
                latest_balance = balance_after

            raw_merchant_name = raw_merchant or raw_type or "icash 交易"
            merchant_name, detected_code = resolve_merchant_code(
                raw_merchant_name, code_tables=code_tables
            )
            category, is_internal = classify_transaction(merchant_name, amount, raw_type)

            occ_key = (
                tx_datetime,
                str(amount),
                raw_merchant_name,
                "" if balance_after is None else str(balance_after),
            )
            occ_idx = occurrences[occ_key]
            occurrences[occ_key] += 1

            record = TransactionRecord(
                account_key=account_key,
                tx_datetime=tx_datetime,
                tx_type=raw_type or ("加值" if amount > 0 else "消費扣款"),
                amount=amount,
                raw_description=" | ".join(v for v in row.values() if v),
                merchant_name=merchant_name,
                balance_after=balance_after,
                location=raw_location,
                category=category,
                is_internal_transfer=is_internal,
                extra={**row, **({"station_or_store_code": detected_code} if detected_code else {})},
            ).with_dedup_hash(occurrence_index=occ_idx)
            records.append(record)

        print(f"成功解析 {len(records)} 筆 icash 交易明細。")
        return records, latest_balance, raw_rows
