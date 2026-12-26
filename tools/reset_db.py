"""CLI 工具：清空交易資料庫以便完整重新同步測試（不提供網頁操作介面）。

使用方式：
    # 預覽目前各資料表筆數（預設安全模式，不刪除）
    py -3.14 -m tools.reset_db

    # 進入刪除確認流程（會隨機產生 10 碼大小寫混雜英數確認碼，須照樣輸入才執行）
    py -3.14 -m tools.reset_db --confirm

    # 一併清空機構、帳戶與卡片設定（同樣須通過 10 碼確認碼）
    py -3.14 -m tools.reset_db --confirm --all
"""

from __future__ import annotations

import argparse
import secrets
import string
from pathlib import Path

from core.db import DEFAULT_DB_PATH, get_connection, init_db

TX_TABLES = (
    "transaction_edit_history",
    "transaction_overrides",
    "trip_link_history",
    "trip_links",
    "sync_logs",
    "e_ticket_transactions",
)

ACCOUNT_TABLES = (
    "e_ticket_cards",
    "accounts",
    "institutions",
)


def _generate_confirmation_code(length: int = 10) -> str:
    """隨機產生指定長度且至少各含 1 個大寫、小寫與數字的確認碼。"""
    alphabet = string.ascii_letters + string.digits
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c.isupper() for c in code)
            and any(c.islower() for c in code)
            and any(c.isdigit() for c in code)
        ):
            return code


def main() -> None:
    parser = argparse.ArgumentParser(description="清空 BankDataCollector 本機 SQLite 交易資料")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="資料庫路徑（預設 data/bank_collector.db）")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="進入互動確認流程（需輸入系統隨機產生的 10 碼大小寫混雜英數確認碼）",
    )
    parser.add_argument("--all", action="store_true", help="一併刪除機構、帳戶與卡片設定")
    args = parser.parse_args()

    db_path = Path(args.db)
    init_db(db_path)

    target_tables = list(TX_TABLES)
    if args.all:
        target_tables.extend(ACCOUNT_TABLES)

    with get_connection(db_path) as conn:
        print(f"資料庫：{db_path}")
        print("目前各資料表筆數：")
        for tbl in target_tables:
            cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            print(f"  - {tbl}: {cnt}")

        if not args.confirm:
            print("\n（預覽模式，尚未刪除任何資料。若確定要清空，請加上 --confirm 參數進入驗證流程。）")
            return

        code = _generate_confirmation_code(10)
        print("\n⚠️ 即將永久清空上述資料表內容，此操作無法復原。")
        print(f"請照樣輸入以下 10 碼確認碼（區分大小寫）：\n\n    {code}\n")

        try:
            user_input = input("確認碼：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消，未刪除任何資料。")
            return

        if not secrets.compare_digest(user_input, code):
            print("\n確認碼不相符，已中止操作，未刪除任何資料。")
            return

        for tbl in target_tables:
            conn.execute(f"DELETE FROM {tbl}")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (tbl,))

        if not args.all:
            conn.execute("UPDATE accounts SET last_balance = NULL, last_synced_at = NULL")

    print("\n已完成清空。現在可以重新執行同步測試。")


if __name__ == "__main__":
    main()
