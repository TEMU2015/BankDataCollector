"""全局測試環境管理 CLI：一鍵建立／複製／重置／備份／還原資料庫與執行煙霧測試。

使用方式：
    # 查看目前正式與測試資料庫狀態及備份清單
    py -3.14 -m tools.test_env status

    # 清空並重建測試資料庫，寫入確定性假資料（含電子票證、郵局 v3、永豐金證券）
    py -3.14 -m tools.test_env reset
    py -3.14 -m tools.test_env seed

    # 從正式資料庫唯讀複製一份快照到 bank_collector_test.db
    py -3.14 -m tools.test_env clone

    # 開發大改動前先備份正式資料庫（寫入 data/backups/）
    py -3.14 -m tools.test_env backup --tag before_refactor

    # 異常時從備份檔還原正式資料庫
    py -3.14 -m tools.test_env restore data/backups/<檔名>.db

    # 在隔離暫存資料庫執行自動化煙霧測試（不碰觸正式與既有測試檔）
    py -3.14 -m tools.test_env check
"""

from __future__ import annotations

import argparse
import sqlite3
import tempfile
from pathlib import Path

from core.db import (
    BACKUPS_DIR,
    PROD_DB_PATH,
    TEST_DB_PATH,
    backup_database,
    get_connection,
    init_db,
    is_test_db_path,
    restore_database,
)


def _table_counts(db_path: Path) -> dict[str, int]:
    if not db_path.exists():
        return {}
    tables = (
        "accounts",
        "sync_logs",
        "e_ticket_transactions",
        "bank_transactions",
        "securities_positions",
        "securities_settlements",
        "securities_trades",
        "securities_profit_loss",
    )
    out: dict[str, int] = {}
    with get_connection(db_path) as conn:
        existing = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for tbl in tables:
            if tbl in existing:
                out[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
    return out


def cmd_status() -> None:
    for label, path in (("正式 DB", PROD_DB_PATH), ("測試 DB", TEST_DB_PATH)):
        exists = path.exists()
        print(f"{label}：{path}（{'存在' if exists else '尚未建立'}）")
        if exists:
            for tbl, cnt in _table_counts(path).items():
                print(f"  - {tbl}: {cnt}")
    print(f"\n備份目錄：{BACKUPS_DIR}")
    if BACKUPS_DIR.exists():
        backups = sorted(BACKUPS_DIR.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in backups[:10]:
            print(f"  - {p.name} ({p.stat().st_size:,} bytes)")
        if not backups:
            print("  - （目前尚無備份檔）")
    else:
        print("  - （尚未建立）")


def cmd_reset(db_path: Path) -> None:
    if not is_test_db_path(db_path):
        raise SystemExit(f"安全防護：reset 僅允許操作測試資料庫（檔名須含 test），拒絕：{db_path}")
    if db_path.exists():
        db_path.unlink()
    init_db(db_path)
    print(f"[TEST MODE] 已清空並重新初始化測試資料庫：{db_path}")


def cmd_seed(db_path: Path) -> None:
    from tools.seed_fixtures import seed_test_database

    summary = seed_test_database(db_path)
    print(f"[TEST MODE] 已寫入確定性假資料至：{db_path}")
    for k, v in summary.items():
        print(f"  - {k}: 新增 {v} 筆")


def cmd_clone(src_path: Path, dst_path: Path) -> None:
    if not is_test_db_path(dst_path):
        raise SystemExit(f"安全防護：clone 目標必須為測試資料庫，拒絕：{dst_path}")
    if not src_path.exists():
        raise SystemExit(f"找不到來源資料庫：{src_path}")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(src_path)) as src_conn, sqlite3.connect(str(dst_path)) as dst_conn:
        src_conn.backup(dst_conn)
    init_db(dst_path)
    print(f"[TEST MODE] 已從 {src_path} 複製快照至測試資料庫：{dst_path}")


def cmd_backup(src_path: Path, tag: str) -> None:
    dest = backup_database(src_path, BACKUPS_DIR, tag=tag)
    print(f"已建立安全備份：{dest}")


def cmd_restore(backup_file: Path, target_path: Path, yes: bool) -> None:
    if not yes:
        try:
            ans = input(f"⚠️ 即將以 {backup_file} 覆蓋 {target_path}，確定請輸入 RESTORE：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return
        if ans != "RESTORE":
            print("輸入不符，已中止還原。")
            return
    dst, safety = restore_database(backup_file, target_path)
    if safety:
        print(f"已先自動保存還原前快照：{safety}")
    print(f"已完成還原：{dst}")


def cmd_check() -> None:
    """執行離線自動化煙霧測試（暫存資料庫，不碰正式或既有測試庫）。"""
    from tools.delete_sync import _get_sync_log, delete_sync_batch, find_matching_rows
    from tools.seed_fixtures import seed_test_database

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "smoke_test.db"
        seed_test_database(tmp_db)

        with get_connection(tmp_db) as conn:
            # 1. 驗證郵局 v3 解析規則
            postal = conn.execute(
                "SELECT counterparty_bank_code, counterparty_account, branch_code, remark FROM bank_transactions WHERE summary='郵務支付' AND branch_code='003107'"
            ).fetchone()
            assert postal and tuple(postal) == ("", "", "003107", "票品"), f"郵務支付解析錯誤：{postal}"

            icash = conn.execute(
                "SELECT counterparty_account, tx_seq, remark FROM bank_transactions WHERE summary='愛金卡'"
            ).fetchone()
            assert icash and tuple(icash) == ("", "0261206999999", "電支消費"), f"愛金卡解析錯誤：{icash}"

            ep = conn.execute(
                "SELECT counterparty_account, tx_seq, remark FROM bank_transactions WHERE summary='悠遊付'"
            ).fetchone()
            assert ep and tuple(ep) == ("", "0261101999999", "DEPST"), f"悠遊付 DEPST 解析錯誤：{ep}"

            m1 = conn.execute(
                "SELECT machine_bank_code, machine_id FROM bank_transactions WHERE remark='測試跨行轉出'"
            ).fetchone()
            assert m1 and tuple(m1) == ("700", "TBMT34D8"), f"破折號機器碼解析錯誤：{m1}"

            m2 = conn.execute(
                "SELECT machine_bank_code, machine_id FROM bank_transactions WHERE remark='測試一銀轉入'"
            ).fetchone()
            assert m2 and tuple(m2) == ("007", "00799999"), f"連碼機器碼解析錯誤：{m2}"

            interest = conn.execute(
                "SELECT counterparty_bank_code, counterparty_account, branch_code FROM bank_transactions WHERE summary='利息'"
            ).fetchone()
            assert interest and tuple(interest) == ("", "OF-900000", "900000"), f"利息解析錯誤：{interest}"

            half = conn.execute(
                "SELECT memo FROM bank_transactions WHERE memo LIKE '%MS365%'"
            ).fetchone()
            assert half is not None, "全形轉半形未生效"
            print("[PASS] 1. 郵局 v3 解析規則與資料庫寫入")

            # 2. 驗證精準 sync_log_id 刪除（刪除郵局新批次，舊批次不受影響）
            sl_new = conn.execute(
                "SELECT id FROM sync_logs WHERE message LIKE '%Seed 郵局新批次%'"
            ).fetchone()
            assert sl_new is not None
            mode, matches = find_matching_rows(conn, _get_sync_log(conn, int(sl_new[0])), window_seconds=5)
            assert mode == "exact_sync_log_id", mode
            delete_sync_batch(conn, int(sl_new[0]), matches, keep_log=False)
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE summary='愛金卡'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE summary='悠遊付'").fetchone()[0] == 1
            print("[PASS] 2. delete_sync 精準批次刪除（舊批次保留）")

            # 3. 驗證舊版無 sync_log_id 時間窗備援刪除
            sl_leg = conn.execute(
                "SELECT id FROM sync_logs WHERE message LIKE '%Seed 模擬舊版%'"
            ).fetchone()
            assert sl_leg is not None
            lg_mode, lg_matches = find_matching_rows(conn, _get_sync_log(conn, int(sl_leg[0])), window_seconds=5)
            assert lg_mode == "legacy_window_±5s", lg_mode
            delete_sync_batch(conn, int(sl_leg[0]), lg_matches, keep_log=False)
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='seed:bk:legacy:target'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='seed:bk:legacy:out'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='seed:bk:legacy:other'").fetchone()[0] == 1
            print("[PASS] 3. delete_sync 舊版時間窗備援（他行與窗外保留）")

            # 4. 驗證電子票證子表清理
            sl_et_new = conn.execute(
                "SELECT id FROM sync_logs WHERE message='Seed 電子票證新批次'"
            ).fetchone()
            assert sl_et_new is not None
            et_mode, et_matches = find_matching_rows(conn, _get_sync_log(conn, int(sl_et_new[0])), window_seconds=5)
            assert et_mode == "exact_sync_log_id"
            delete_sync_batch(conn, int(sl_et_new[0]), et_matches, keep_log=False)
            assert conn.execute("SELECT COUNT(*) FROM e_ticket_transactions WHERE dedup_hash='seed:et:new:2'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM transaction_overrides").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM transaction_edit_history").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM trip_links").fetchone()[0] == 1
            print("[PASS] 4. 電子票證子表連動清理（舊行程連結保留）")

    print("\n✅ 全局測試模式煙霧測試全部通過（使用隔離暫存資料庫）。")


def main() -> None:
    parser = argparse.ArgumentParser(description="BankDataCollector 全局測試環境管理工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="檢視正式與測試資料庫狀態及備份清單")

    p_reset = sub.add_parser("reset", help="清空並重新初始化測試資料庫")
    p_reset.add_argument("--db", default=str(TEST_DB_PATH))

    p_seed = sub.add_parser("seed", help="寫入確定性假資料至測試資料庫")
    p_seed.add_argument("--db", default=str(TEST_DB_PATH))

    p_clone = sub.add_parser("clone", help="從正式資料庫唯讀複製一份到測試資料庫")
    p_clone.add_argument("--src", default=str(PROD_DB_PATH))
    p_clone.add_argument("--dst", default=str(TEST_DB_PATH))

    p_bak = sub.add_parser("backup", help="備份正式資料庫至 data/backups/")
    p_bak.add_argument("--db", default=str(PROD_DB_PATH))
    p_bak.add_argument("--tag", default="")

    p_res = sub.add_parser("restore", help="從備份檔還原資料庫")
    p_res.add_argument("backup_file", help="備份檔案路徑")
    p_res.add_argument("--db", default=str(PROD_DB_PATH))
    p_res.add_argument("--yes", action="store_true")

    sub.add_parser("check", help="執行離線自動化煙霧測試（暫存 DB）")

    args = parser.parse_args()
    if args.cmd == "status":
        cmd_status()
    elif args.cmd == "reset":
        cmd_reset(Path(args.db))
    elif args.cmd == "seed":
        cmd_seed(Path(args.db))
    elif args.cmd == "clone":
        cmd_clone(Path(args.src), Path(args.dst))
    elif args.cmd == "backup":
        cmd_backup(Path(args.db), args.tag)
    elif args.cmd == "restore":
        cmd_restore(Path(args.backup_file), Path(args.db), args.yes)
    elif args.cmd == "check":
        cmd_check()


if __name__ == "__main__":
    main()
