import getpass
import os
import time
from pathlib import Path

from selenium import webdriver

from core.db import (
    DEFAULT_DB_PATH,
    ensure_easycard_account,
    ensure_icash_account,
    ensure_ipass_account,
    get_connection,
    init_db,
    insert_e_ticket_transactions,
    log_sync,
    update_sync_log,
)
from crawlers.easycard_crawler import EasyCardCrawler
from crawlers.icash_crawler import IcashCrawler
from crawlers.ipass_crawler import IPassCrawler
from web.dashboard import DEFAULT_REPORT_PATH, generate_report

CARD_NO_ENV = "ICASH_CARD_NO"
ID_NO_ENV = "ICASH_ID_NO"
IPASS_CARD_NO_ENV = "IPASS_CARD_NO"
IPASS_ID_LAST4_ENV = "IPASS_ID_LAST4"
EASYCARD_CARD_NO_ENV = "EASYCARD_CARD_NO"
EASYCARD_BIRTHDAY_ENV = "EASYCARD_BIRTHDAY"
DRIVER_PATH_ENV = "CHROME_DRIVER_PATH"

_INST_DISPLAY_NAMES = {
    "icash": "icash 2.0",
    "ipass": "iPASS 一卡通",
    "easycard": "EasyCard 悠遊卡",
    "sinopac_sec": "永豐金證券",
    "post_700": "中華郵政 (700)",
    "ktb_054": "京城銀行 (054)",
    "skbank_103": "新光銀行 (103)",
}


def _active_db_path() -> Path:
    """依目前正式／測試模式回傳實際使用的 SQLite 資料庫路徑。"""
    from core.db import TEST_DB_PATH, is_test_mode

    return TEST_DB_PATH if is_test_mode() else DEFAULT_DB_PATH


def load_dotenv_file(dotenv_path: Path | None = None) -> None:
    """使用標準庫讀取專案 .env 檔，僅在環境變數尚未設定時填入。"""
    path = dotenv_path or Path(__file__).resolve().parent / ".env"
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def get_required_env(name: str) -> str:
    """讀取必要環境變數，避免把卡號或身分證字號硬編碼在程式碼中。"""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"請先設定環境變數 {name}（或在專案目錄的 .env 中填入）。")
    return value


def create_chrome_driver(driver_path: str | None = None) -> webdriver.Chrome:
    """建立 Chrome WebDriver；未指定路徑時交由 Selenium Manager 自動配對 Chrome 版本。"""
    if driver_path:
        service = webdriver.chrome.service.Service(executable_path=driver_path)
        return webdriver.Chrome(service=service)
    return webdriver.Chrome()


def _unlock_vault() -> tuple[object, bytes] | tuple[None, None]:
    vault_path = Path("data") / "vault.db"
    if not vault_path.exists():
        return None, None
    from core.vault import EncryptedVault

    vault = EncryptedVault(vault_path)
    master_pw = getpass.getpass("偵測到加密憑證保險箱，請輸入主密碼解鎖：")
    key = vault.unlock(master_pw)
    return vault, key


def _list_vault_labels(vault: object, institution: str) -> list[str]:
    entries = vault.list_entries_detailed()  # type: ignore[attr-defined]
    labels: list[str] = []
    for inst, acct, _fld, _upd in entries:
        if inst == institution and acct not in labels:
            labels.append(acct)
    return labels


def load_sync_targets() -> list[dict[str, str]]:
    """載入可同步的電子票證目標（優先自 data/vault.db 讀取多卡資料）。"""
    targets: list[dict[str, str]] = []
    vault, key = _unlock_vault()
    if vault is not None and key is not None:
        for label in _list_vault_labels(vault, "icash"):
            card_no = vault.get_secret("icash", "card_no", key, account_label=label)  # type: ignore[attr-defined]
            id_no = vault.get_secret("icash", "id_no", key, account_label=label)  # type: ignore[attr-defined]
            if card_no and id_no:
                targets.append(
                    {
                        "type": "icash",
                        "label": label,
                        "card_no": card_no,
                        "id_no": id_no,
                    }
                )
        for label in _list_vault_labels(vault, "ipass"):
            card_no = vault.get_secret("ipass", "card_no", key, account_label=label)  # type: ignore[attr-defined]
            id_last4 = vault.get_secret("ipass", "id_last4", key, account_label=label) or ""  # type: ignore[attr-defined]
            if card_no:
                targets.append(
                    {
                        "type": "ipass",
                        "label": label,
                        "card_no": card_no,
                        "id_last4": id_last4,
                    }
                )
        for label in _list_vault_labels(vault, "easycard"):
            card_no = vault.get_secret("easycard", "card_no", key, account_label=label)  # type: ignore[attr-defined]
            birthday = (
                vault.get_secret("easycard", "birthday_mmdd", key, account_label=label)  # type: ignore[attr-defined]
                or vault.get_secret("easycard", "birthday", key, account_label=label)  # type: ignore[attr-defined]
                or ""
            )
            if card_no:
                targets.append(
                    {
                        "type": "easycard",
                        "label": label,
                        "card_no": card_no,
                        "birthday": birthday,
                    }
                )
        for label in _list_vault_labels(vault, "9a00"):
            api_key = vault.get_secret("9a00", "api_key", key, account_label=label)  # type: ignore[attr-defined]
            secret_key = vault.get_secret("9a00", "secret_key", key, account_label=label)  # type: ignore[attr-defined]
            if api_key and secret_key:
                targets.append(
                    {
                        "type": "sinopac_sec",
                        "label": label,
                        "api_key": api_key,
                        "secret_key": secret_key,
                    }
                )
        for label in _list_vault_labels(vault, "700"):
            id_no = vault.get_secret("700", "id_no", key, account_label=label) or ""  # type: ignore[attr-defined]
            user_id = vault.get_secret("700", "user_id", key, account_label=label) or ""  # type: ignore[attr-defined]
            password = vault.get_secret("700", "password", key, account_label=label) or ""  # type: ignore[attr-defined]
            if id_no and user_id and password:
                targets.append(
                    {
                        "type": "post_700",
                        "label": label,
                        "id_no": id_no,
                        "user_id": user_id,
                        "password": password,
                        "vault": vault,
                        "vault_key": key,
                    }
                )
        for label in _list_vault_labels(vault, "054"):
            id_no = vault.get_secret("054", "id_no", key, account_label=label) or ""  # type: ignore[attr-defined]
            user_id = vault.get_secret("054", "user_id", key, account_label=label) or ""  # type: ignore[attr-defined]
            password = vault.get_secret("054", "password", key, account_label=label) or ""  # type: ignore[attr-defined]
            if id_no and user_id and password:
                targets.append(
                    {
                        "type": "ktb_054",
                        "label": label,
                        "id_no": id_no,
                        "user_id": user_id,
                        "password": password,
                        "vault": vault,
                        "vault_key": key,
                    }
                )
        for label in _list_vault_labels(vault, "103"):
            id_no = vault.get_secret("103", "id_no", key, account_label=label) or ""  # type: ignore[attr-defined]
            user_id = vault.get_secret("103", "user_id", key, account_label=label) or ""  # type: ignore[attr-defined]
            password = vault.get_secret("103", "password", key, account_label=label) or ""  # type: ignore[attr-defined]
            if id_no and user_id and password:
                targets.append(
                    {
                        "type": "skbank_103",
                        "label": label,
                        "id_no": id_no,
                        "user_id": user_id,
                        "password": password,
                        "vault": vault,
                        "vault_key": key,
                    }
                )

    if not targets:
        if os.environ.get(CARD_NO_ENV) and os.environ.get(ID_NO_ENV):
            targets.append(
                {
                    "type": "icash",
                    "label": "env",
                    "card_no": get_required_env(CARD_NO_ENV),
                    "id_no": get_required_env(ID_NO_ENV),
                }
            )
        if os.environ.get(IPASS_CARD_NO_ENV):
            targets.append(
                {
                    "type": "ipass",
                    "label": "env",
                    "card_no": get_required_env(IPASS_CARD_NO_ENV),
                    "id_last4": os.environ.get(IPASS_ID_LAST4_ENV, ""),
                }
            )
        if os.environ.get(EASYCARD_CARD_NO_ENV):
            targets.append(
                {
                    "type": "easycard",
                    "label": "env",
                    "card_no": get_required_env(EASYCARD_CARD_NO_ENV),
                    "birthday": os.environ.get(EASYCARD_BIRTHDAY_ENV, ""),
                }
            )

    return targets


def _choose_targets(targets: list[dict[str, str]]) -> list[dict[str, str]]:
    if len(targets) <= 1:
        return targets

    print("\n偵測到以下可同步的帳戶／卡片：")
    for idx, t in enumerate(targets, start=1):
        name = _INST_DISPLAY_NAMES.get(t["type"], t["type"])
        suffix = "（純帳務 API）" if t["type"] == "sinopac_sec" else ""
        print(f"  {idx}. {name} [{t['label']}]{suffix}")
    print("  0. 全部同步")

    choice = input("請選擇要同步的編號（直接按 Enter 預設 0 全部同步）：").strip()
    if not choice or choice == "0":
        return targets
    if choice.isdigit() and 1 <= int(choice) <= len(targets):
        return [targets[int(choice) - 1]]
    print("輸入無效，預設全部同步。")
    return targets


def _run_sinopac_securities_target(target: dict[str, str]) -> None:
    label = target["label"]
    inst_name = _INST_DISPLAY_NAMES["sinopac_sec"]
    print(f"\n--- 開始同步 {inst_name} [{label}]（所有台股帳戶 · 純帳務唯讀） ---")
    try:
        from crawlers.sec_9a00_sinopac import SinopacSecuritiesSync

        res = SinopacSecuritiesSync(target["api_key"], target["secret_key"]).sync_to_db(
            db_path=_active_db_path(),
            account_label=label,
        )
        for item in res.get("synced_accounts", []):
            print(
                f"完成：帳號 {item['masked_account_no']} · 庫存 {item['positions_count']} 檔 · "
                f"交割款 {item['settlements_count']} 筆 · 損益新增 {item['profit_loss_inserted']} 筆 "
                f"（略過重複 {item['profit_loss_skipped']} 筆）"
            )
        for skip in res.get("skipped_accounts", []):
            print(f"略過帳號 {skip['masked_account_no']}：{skip['reason']}")
    except Exception as exc:
        print(f"同步 {inst_name} [{label}] 時發生錯誤: {exc}")
        with get_connection(_active_db_path()) as conn:
            log_sync(conn, None, inst_name, "failed", message=str(exc))


def _run_post_700_target(target: dict[str, str], driver: webdriver.Chrome | None = None) -> None:
    label = target["label"]
    inst_name = _INST_DISPLAY_NAMES["post_700"]
    print(f"\n--- 開始同步 {inst_name} [{label}]（純查詢唯讀模式） ---")
    crawler = None
    try:
        from crawlers.bank_700_post_office import PostOfficeCrawler

        crawler = PostOfficeCrawler(
            id_no=target["id_no"],
            user_id=target["user_id"],
            password=target["password"],
            driver=driver,
        )
        res = crawler.sync_to_db(
            db_path=_active_db_path(),
            account_label=label,
            vault=target.get("vault"),
            vault_key=target.get("vault_key"),
        )
        for acc in res.get("accounts", []):
            print(
                f"完成：存簿 {acc['masked_no']} · 解析 {acc['parsed']} 筆 · "
                f"新增 {acc['inserted']} 筆（略過重複 {acc['skipped']} 筆）"
            )
    except Exception as exc:
        print(f"同步 {inst_name} [{label}] 時發生錯誤: {exc}")
        with get_connection(_active_db_path()) as conn:
            log_sync(conn, None, inst_name, "failed", message=str(exc))
    finally:
        if crawler is not None:
            crawler.close()


def _run_ktb_054_target(target: dict[str, str], driver: webdriver.Chrome | None = None) -> None:
    label = target["label"]
    inst_name = _INST_DISPLAY_NAMES["ktb_054"]
    print(f"\n--- 開始同步 {inst_name} [{label}]（純查詢唯讀模式） ---")
    crawler = None
    try:
        from datetime import datetime
        from crawlers.bank_054_ktb import KtbCrawler

        crawler = KtbCrawler(driver=driver)
        res = crawler.sync_to_db(
            id_no=target["id_no"],
            user_id=target["user_id"],
            password=target["password"],
            db_path=_active_db_path(),
            month_label=datetime.now().strftime("%Y/%m"),
            vault=target.get("vault"),
            vault_key=target.get("vault_key"),
            vault_label=label,
        )
        print(f"完成：{res.get('message', '')}")
    except Exception as exc:
        print(f"同步 {inst_name} [{label}] 時發生錯誤: {exc}")
        with get_connection(_active_db_path()) as conn:
            log_sync(conn, None, inst_name, "failed", message=str(exc))
    finally:
        if crawler is not None:
            crawler.close()


def _run_skbank_103_target(target: dict[str, str], driver: webdriver.Chrome | None = None) -> None:
    label = target["label"]
    inst_name = _INST_DISPLAY_NAMES["skbank_103"]
    print(f"\n--- 開始同步 {inst_name} [{label}]（純查詢唯讀模式） ---")
    crawler = None
    try:
        from crawlers.bank_103_skbank import SkbankCrawler

        crawler = SkbankCrawler(driver=driver)
        res = crawler.sync_to_db(
            id_no=target["id_no"],
            user_id=target["user_id"],
            password=target["password"],
            db_path=_active_db_path(),
            manual_query=False,
            vault=target.get("vault"),
            vault_key=target.get("vault_key"),
            vault_label=label,
        )
        print(f"完成：{res.get('message', '')}")
    except Exception as exc:
        print(f"同步 {inst_name} [{label}] 時發生錯誤: {exc}")
        with get_connection(_active_db_path()) as conn:
            log_sync(conn, None, inst_name, "failed", message=str(exc))
    finally:
        if crawler is not None:
            crawler.close()


def _run_single_target(driver: webdriver.Chrome, target: dict[str, str]) -> None:
    target_type = target["type"]
    label = target["label"]
    inst_name = _INST_DISPLAY_NAMES.get(target_type, target_type)
    alias = f"{inst_name} ({label})" if label not in ("default", "env") else None
    account_id: int | None = None

    print(f"\n--- 開始同步 {inst_name} [{label}] ---")
    try:
        if target_type == "icash":
            crawler = IcashCrawler(driver, target["card_no"], target["id_no"])
            with get_connection(_active_db_path()) as conn:
                account_id = ensure_icash_account(conn, crawler.masked_card_no, alias=alias)
        elif target_type == "easycard":
            crawler = EasyCardCrawler(driver, target["card_no"], target.get("birthday", ""))
            with get_connection(_active_db_path()) as conn:
                account_id = ensure_easycard_account(conn, crawler.masked_card_no, alias=alias)
        else:
            crawler = IPassCrawler(driver, target["card_no"], target.get("id_last4", ""))
            with get_connection(_active_db_path()) as conn:
                account_id = ensure_ipass_account(conn, crawler.masked_card_no, alias=alias)

        submitted = crawler.login()
        if not submitted:
            with get_connection(_active_db_path()) as conn:
                log_sync(conn, account_id, inst_name, "failed", message="表單填寫或送出失敗")
            return

        records, latest_balance, _ = crawler.fetch_transactions()
        with get_connection(_active_db_path()) as conn:
            if records:
                sync_log_id = log_sync(conn, account_id, inst_name, "running", message="寫入中")
                inserted, skipped = insert_e_ticket_transactions(
                    conn,
                    account_id,
                    records,
                    latest_balance=latest_balance,
                    sync_log_id=sync_log_id,
                )
                update_sync_log(
                    conn,
                    sync_log_id,
                    status="success",
                    inserted_count=inserted,
                    skipped_count=skipped,
                    message="同步完成",
                )
                print(f"資料庫寫入完成：新增 {inserted} 筆，略過重複 {skipped} 筆。")
            else:
                log_sync(
                    conn,
                    account_id,
                    inst_name,
                    "empty",
                    message="查無明細或無法解析結果表格",
                )
    except Exception as exc:
        print(f"同步 {inst_name} [{label}] 時發生錯誤: {exc}")
        with get_connection(_active_db_path()) as conn:
            log_sync(conn, account_id, inst_name, "failed", message=str(exc))


def automated_sync(*, test_mode: bool = False) -> None:
    """執行電子票證、證券與銀行同步並產生本機總覽報表（支援測試資料庫模式）。"""
    from core.db import enable_test_mode

    if test_mode:
        enable_test_mode()
    db_path = _active_db_path()
    if test_mode:
        print(f"[TEST MODE] 目前使用測試資料庫：{db_path}（不會異動正式資料）")
    print("--- 開始執行帳戶查詢與同步程序 ---")
    load_dotenv_file()
    init_db(db_path)

    try:
        all_targets = load_sync_targets()
        if not all_targets:
            print("找不到任何可用的電子票證或永豐金證券 API 憑證（請先在憑證管理或 .env 設定）。")
            return
        selected = _choose_targets(all_targets)
    except Exception as e:
        print(f"初始化設定失敗: {e}")
        return

    api_targets = [t for t in selected if t["type"] == "sinopac_sec"]
    post_targets = [t for t in selected if t["type"] == "post_700"]
    ktb_targets = [t for t in selected if t["type"] == "ktb_054"]
    skbank_targets = [t for t in selected if t["type"] == "skbank_103"]
    browser_targets = [
        t for t in selected if t["type"] not in ("sinopac_sec", "post_700", "ktb_054", "skbank_103")
    ]

    for target in api_targets:
        _run_sinopac_securities_target(target)

    driver: webdriver.Chrome | None = None
    has_browser_work = bool(post_targets or ktb_targets or skbank_targets or browser_targets)
    if has_browser_work:
        try:
            driver_path = os.environ.get(DRIVER_PATH_ENV) or None
            driver = create_chrome_driver(driver_path)
        except Exception as e:
            print(f"初始化 Chrome 驅動程式失敗: {e}")
            if not api_targets:
                return

    try:
        if driver is not None:
            tab_jobs: list[tuple[str, dict[str, str]]] = (
                [("post_700", t) for t in post_targets]
                + [("ktb_054", t) for t in ktb_targets]
                + [("skbank_103", t) for t in skbank_targets]
                + [("browser", t) for t in browser_targets]
            )
            for idx, (job_kind, target) in enumerate(tab_jobs):
                if idx > 0:
                    prev_handle = driver.current_window_handle
                    driver.switch_to.new_window("tab")
                    new_handle = driver.current_window_handle
                    try:
                        if prev_handle != new_handle and prev_handle in driver.window_handles:
                            driver.switch_to.window(prev_handle)
                            driver.close()
                            driver.switch_to.window(new_handle)
                    except Exception:
                        try:
                            driver.switch_to.window(new_handle)
                        except Exception:
                            pass
                if job_kind == "post_700":
                    _run_post_700_target(target, driver=driver)
                elif job_kind == "ktb_054":
                    _run_ktb_054_target(target, driver=driver)
                elif job_kind == "skbank_103":
                    _run_skbank_103_target(target, driver=driver)
                else:
                    _run_single_target(driver, target)
            # 所有目標同步完成後立即關閉共用瀏覽器，不持續保留分頁
            driver.quit()
            driver = None

        report_output = (
            DEFAULT_REPORT_PATH.with_stem(f"{DEFAULT_REPORT_PATH.stem}_test")
            if test_mode
            else DEFAULT_REPORT_PATH
        )
        report_path = generate_report(
            db_path=db_path,
            output_path=report_output,
            open_browser=True,
        )
        print(f"\n已產生並開啟同步結果總覽：{report_path.resolve()}")
    finally:
        if driver is not None:
            driver.quit()
        print("--- 程式執行結束 ---")


def start_web_server(*, test_mode: bool = False) -> None:
    """啟動本機互動式儀表板伺服器。"""
    from core.db import TEST_DB_PATH, enable_test_mode
    from web.dashboard_server import DEFAULT_HOST, DEFAULT_PORT, run_server

    if test_mode:
        enable_test_mode()
        run_server(db_path=TEST_DB_PATH, host=DEFAULT_HOST, port=8767, open_browser=True)
    else:
        run_server(db_path=DEFAULT_DB_PATH, host=DEFAULT_HOST, port=DEFAULT_PORT, open_browser=True)


if __name__ == "__main__":
    import sys

    args = set(sys.argv[1:])
    if "--web-test" in args:
        start_web_server(test_mode=True)
    elif "--web" in args:
        start_web_server(test_mode=False)
    elif "--sync-test" in args or "--test" in args:
        automated_sync(test_mode=True)
    elif "--sync" in args:
        automated_sync(test_mode=False)
    else:
        print("\nBankDataCollector 主選單")
        print("  1. 執行帳戶同步（正式 data/bank_collector.db）")
        print("  2. 執行帳戶同步（測試 data/bank_collector_test.db）")
        print("  3. 啟動網頁儀表板（正式 127.0.0.1:8766）")
        print("  4. 啟動網頁儀表板（測試 127.0.0.1:8767）")
        choice = input("請選擇功能（直接按 Enter 預設 1）：").strip()
        if choice == "2":
            automated_sync(test_mode=True)
        elif choice == "3":
            start_web_server(test_mode=False)
        elif choice == "4":
            start_web_server(test_mode=True)
        else:
            automated_sync(test_mode=False)
