"""CLI 工具：精準刪除單次／單一機構的同步內容（不影響其他舊有紀錄）。

支援所有同步資料表：
  - e_ticket_transactions（一併清除對應交易的 overrides / edit_history / trip_links）
  - bank_transactions
  - securities_positions
  - securities_settlements
  - securities_profit_loss
  - securities_trades

比對策略：
  1. 新版同步（優先）：依各表寫入的 `sync_log_id` 精準比對該次同步批次。
  2. 舊版相容（備援）：若該筆 sync_logs 早於升級（無 `sync_log_id` 標記），
     則僅比對「相同 account_id」且時間戳落於 `synced_at ± window_seconds`（預設 5 秒）內的未標記列。

使用方式：
    # 互動式列出近期同步紀錄並選擇要刪除的批次
    py -3.14 -m tools.delete_sync

    # 僅列出近期同步紀錄（可篩選機構或帳戶）
    py -3.14 -m tools.delete_sync --list --institution 郵政

    # 預覽刪除指定 sync_log_id（不實際刪除）
    py -3.14 -m tools.delete_sync --sync-id 12 --dry-run

    # 刪除指定 sync_log_id（會顯示各表筆數並要求輸入 ID 確認）
    py -3.14 -m tools.delete_sync --sync-id 12
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.db import DEFAULT_DB_PATH, get_connection, init_db

# (table_name, timestamp_column, display_label)
SYNC_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("e_ticket_transactions", "created_at", "電子票證交易"),
    ("bank_transactions", "created_at", "銀行／郵局交易"),
    ("securities_positions", "snapshot_at", "證券持股快照"),
    ("securities_settlements", "synced_at", "證券交割款"),
    ("securities_profit_loss", "synced_at", "證券已實現損益"),
    ("securities_trades", "synced_at", "證券成交紀錄"),
)


def _parse_iso(ts: str) -> datetime | None:
    raw = str(ts or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _time_window(synced_at: str, window_seconds: int) -> tuple[str, str] | None:
    dt = _parse_iso(synced_at)
    if dt is None:
        return None
    pad = max(0, int(window_seconds))
    start = (dt - timedelta(seconds=pad)).isoformat(timespec="seconds")
    end = (dt + timedelta(seconds=pad)).isoformat(timespec="seconds")
    return start, end


def _fetch_sync_logs(
    conn: sqlite3.Connection,
    *,
    limit: int = 20,
    institution: str = "",
    account_id: int | None = None,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if institution.strip():
        where.append("sl.institution_name LIKE ?")
        params.append(f"%{institution.strip()}%")
    if account_id is not None:
        where.append("sl.account_id = ?")
        params.append(int(account_id))
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    params.append(max(1, int(limit)))
    rows = conn.execute(
        f"""
        SELECT sl.id, sl.account_id, sl.institution_name, sl.status,
               sl.inserted_count, sl.skipped_count, sl.message, sl.synced_at,
               a.alias AS account_alias, a.masked_no AS account_masked_no
        FROM sync_logs sl
        LEFT JOIN accounts a ON sl.account_id = a.id
        {where_sql}
        ORDER BY sl.id DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def _get_sync_log(conn: sqlite3.Connection, sync_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT sl.id, sl.account_id, sl.institution_name, sl.status,
               sl.inserted_count, sl.skipped_count, sl.message, sl.synced_at,
               a.alias AS account_alias, a.masked_no AS account_masked_no
        FROM sync_logs sl
        LEFT JOIN accounts a ON sl.account_id = a.id
        WHERE sl.id = ?
        """,
        (int(sync_id),),
    ).fetchone()
    return dict(row) if row else None


def find_matching_rows(
    conn: sqlite3.Connection,
    sync_log: dict[str, Any],
    *,
    window_seconds: int = 5,
) -> tuple[str, dict[str, list[int]]]:
    """回傳 (比對模式, {table_name: [row_ids]})。"""
    sync_id = int(sync_log["id"])
    exact_matches: dict[str, list[int]] = {}
    has_exact = False
    for tbl, _, _ in SYNC_TARGETS:
        ids = [
            int(r[0])
            for r in conn.execute(
                f"SELECT id FROM {tbl} WHERE sync_log_id = ? ORDER BY id ASC",
                (sync_id,),
            ).fetchall()
        ]
        if ids:
            has_exact = True
        exact_matches[tbl] = ids

    if has_exact:
        return "exact_sync_log_id", exact_matches

    # 舊版相容：僅針對 sync_log_id IS NULL 且相同 account_id、落在時間窗內的資料列
    legacy_matches: dict[str, list[int]] = {tbl: [] for tbl, _, _ in SYNC_TARGETS}
    account_id = sync_log.get("account_id")
    window = _time_window(str(sync_log.get("synced_at") or ""), window_seconds)
    if account_id is None or window is None:
        return "legacy_no_window", legacy_matches

    start_iso, end_iso = window
    for tbl, ts_col, _ in SYNC_TARGETS:
        ids = [
            int(r[0])
            for r in conn.execute(
                f"""
                SELECT id FROM {tbl}
                WHERE sync_log_id IS NULL
                  AND account_id = ?
                  AND {ts_col} BETWEEN ? AND ?
                ORDER BY id ASC
                """,
                (int(account_id), start_iso, end_iso),
            ).fetchall()
        ]
        legacy_matches[tbl] = ids
    return f"legacy_window_±{max(0, int(window_seconds))}s", legacy_matches


def _count_related_eticket_deps(conn: sqlite3.Connection, tx_ids: list[int]) -> dict[str, int]:
    if not tx_ids:
        return {"transaction_overrides": 0, "transaction_edit_history": 0, "trip_links": 0}
    placeholders = ",".join("?" for _ in tx_ids)
    ov = conn.execute(
        f"SELECT COUNT(*) FROM transaction_overrides WHERE tx_id IN ({placeholders})",
        tx_ids,
    ).fetchone()[0]
    hist = conn.execute(
        f"SELECT COUNT(*) FROM transaction_edit_history WHERE tx_id IN ({placeholders})",
        tx_ids,
    ).fetchone()[0]
    links = conn.execute(
        f"""
        SELECT COUNT(*) FROM trip_links
        WHERE entry_tx_id IN ({placeholders}) OR exit_tx_id IN ({placeholders})
        """,
        tx_ids + tx_ids,
    ).fetchone()[0]
    return {
        "transaction_overrides": int(ov),
        "transaction_edit_history": int(hist),
        "trip_links": int(links),
    }


def delete_sync_batch(
    conn: sqlite3.Connection,
    sync_id: int,
    matches: dict[str, list[int]],
    *,
    keep_log: bool = False,
) -> dict[str, int]:
    """在既有連線交易內刪除指定批次資料，回傳各表實際刪除筆數。"""
    deleted: dict[str, int] = {}

    eticket_ids = matches.get("e_ticket_transactions") or []
    if eticket_ids:
        placeholders = ",".join("?" for _ in eticket_ids)
        c1 = conn.execute(
            f"DELETE FROM transaction_overrides WHERE tx_id IN ({placeholders})",
            eticket_ids,
        )
        c2 = conn.execute(
            f"DELETE FROM transaction_edit_history WHERE tx_id IN ({placeholders})",
            eticket_ids,
        )
        c3 = conn.execute(
            f"""
            DELETE FROM trip_links
            WHERE entry_tx_id IN ({placeholders}) OR exit_tx_id IN ({placeholders})
            """,
            eticket_ids + eticket_ids,
        )
        deleted["transaction_overrides"] = max(0, int(c1.rowcount))
        deleted["transaction_edit_history"] = max(0, int(c2.rowcount))
        deleted["trip_links"] = max(0, int(c3.rowcount))

    for tbl, _, _ in SYNC_TARGETS:
        ids = matches.get(tbl) or []
        if not ids:
            deleted[tbl] = 0
            continue
        placeholders = ",".join("?" for _ in ids)
        cur = conn.execute(f"DELETE FROM {tbl} WHERE id IN ({placeholders})", ids)
        deleted[tbl] = max(0, int(cur.rowcount))

    if not keep_log:
        cur = conn.execute("DELETE FROM sync_logs WHERE id = ?", (int(sync_id),))
        deleted["sync_logs"] = max(0, int(cur.rowcount))
    else:
        deleted["sync_logs"] = 0

    return deleted


def _print_sync_list(
    conn: sqlite3.Connection,
    logs: list[dict[str, Any]],
    *,
    window_seconds: int,
) -> None:
    if not logs:
        print("查無符合條件的同步紀錄。")
        return
    print(f"{'ID':>4}  {'同步時間':<19}  {'機構':<16}  {'帳戶':<22}  {'狀態':<8}  {'新增/略過':<9}  {'目前可刪除筆數'}")
    print("-" * 112)
    for row in logs:
        mode, matches = find_matching_rows(conn, row, window_seconds=window_seconds)
        total = sum(len(v) for v in matches.values())
        tag = "精準" if mode == "exact_sync_log_id" else "舊版"
        acct_label = row.get("account_alias") or row.get("account_masked_no") or (
            f"ID {row['account_id']}" if row.get("account_id") is not None else "—"
        )
        inst = str(row.get("institution_name") or "")[:16]
        acct = str(acct_label)[:22]
        counts_txt = f"{row['inserted_count']}/{row['skipped_count']}"
        print(
            f"{row['id']:>4}  {str(row['synced_at'])[:19]:<19}  {inst:<16}  {acct:<22}  "
            f"{str(row['status']):<8}  {counts_txt:<9}  {total} 筆（{tag}）"
        )


def _print_preview(
    conn: sqlite3.Connection,
    sync_log: dict[str, Any],
    mode: str,
    matches: dict[str, list[int]],
    *,
    keep_log: bool,
) -> int:
    print(f"\n準備刪除同步紀錄 ID={sync_log['id']}")
    print(f"  機構：{sync_log['institution_name']}")
    acct_txt = sync_log.get("account_alias") or sync_log.get("account_masked_no") or sync_log.get("account_id")
    print(f"  帳戶：{acct_txt}")
    print(f"  時間：{sync_log['synced_at']}  狀態：{sync_log['status']}")
    print(f"  訊息：{sync_log.get('message') or '—'}")
    print(f"  比對模式：{mode}")

    print("\n將刪除的資料筆數：")
    total_rows = 0
    for tbl, _, label in SYNC_TARGETS:
        cnt = len(matches.get(tbl) or [])
        total_rows += cnt
        if cnt > 0:
            print(f"  - {tbl}（{label}）：{cnt} 筆")
    if total_rows == 0:
        print("  - （各資料表目前沒有相符的紀錄）")

    eticket_ids = matches.get("e_ticket_transactions") or []
    if eticket_ids:
        deps = _count_related_eticket_deps(conn, eticket_ids)
        for dep_tbl, dep_cnt in deps.items():
            if dep_cnt > 0:
                print(f"  - {dep_tbl}（關聯子資料）：{dep_cnt} 筆")

    print(f"  - sync_logs：{'保留紀錄' if keep_log else '一併刪除（1 筆）'}")
    return total_rows


def run_self_test() -> None:
    """使用暫存 SQLite 資料庫驗證精準批次刪除與舊版時間窗備援（不碰觸正式 DB）。"""
    import tempfile
    from decimal import Decimal

    from core.db import (
        ensure_bank_account,
        ensure_easycard_account,
        ensure_securities_account,
        insert_bank_transactions,
        insert_e_ticket_transactions,
        insert_securities_profit_loss,
        insert_securities_trades,
        log_sync,
        upsert_securities_positions,
        upsert_securities_settlements,
    )
    from core.normalizer import TransactionRecord

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "self_test.db"
        init_db(db_path)

        with get_connection(db_path) as conn:
            et_acc = ensure_easycard_account(conn, "1234", alias="測試悠遊卡")
            bk_acc = ensure_bank_account(conn, "700", "中華郵政（郵局）", "****3484", alias="測試郵局")
            bk_acc2 = ensure_bank_account(conn, "007", "第一銀行", "****9751", alias="測試一銀")
            sec_acc = ensure_securities_account(conn, "9A00", "永豐金證券", "****8888", alias="測試永豐")

            # --- 情境 A：精準 sync_log_id 刪除（覆蓋全部 6 張表與電子票證子表） ---
            b1_et = log_sync(conn, et_acc, "悠遊卡", "success", 1, 0, "舊批次電子票證")
            b2_et = log_sync(conn, et_acc, "悠遊卡", "success", 1, 0, "新批次電子票證")
            insert_e_ticket_transactions(
                conn,
                et_acc,
                [
                    TransactionRecord(
                        account_key="easycard:1234",
                        tx_datetime="2026-12-01 09:00:00",
                        tx_type="扣款",
                        amount=Decimal("-20"),
                        balance_after=Decimal("500"),
                        raw_description="測試舊扣款",
                        merchant_name="超商A",
                        location="台南",
                        dedup_hash="et_old_1",
                    )
                ],
                sync_log_id=b1_et,
            )
            insert_e_ticket_transactions(
                conn,
                et_acc,
                [
                    TransactionRecord(
                        account_key="easycard:1234",
                        tx_datetime="2026-12-21 09:00:00",
                        tx_type="扣款",
                        amount=Decimal("-35"),
                        balance_after=Decimal("465"),
                        raw_description="測試新扣款",
                        merchant_name="超商B",
                        location="台南",
                        dedup_hash="et_new_2",
                    )
                ],
                sync_log_id=b2_et,
            )
            old_et_id = conn.execute("SELECT id FROM e_ticket_transactions WHERE dedup_hash='et_old_1'").fetchone()[0]
            new_et_id = conn.execute("SELECT id FROM e_ticket_transactions WHERE dedup_hash='et_new_2'").fetchone()[0]
            conn.execute(
                "INSERT INTO transaction_overrides (tx_id, category, updated_at) VALUES (?, '餐飲', '2026-12-01T09:01:00')",
                (old_et_id,),
            )
            conn.execute(
                "INSERT INTO transaction_overrides (tx_id, category, updated_at) VALUES (?, '餐飲', '2026-12-21T09:01:00')",
                (new_et_id,),
            )
            conn.execute(
                "INSERT INTO transaction_edit_history (tx_id, field_name, old_value, new_value, edited_at) VALUES (?, 'category', '其他', '餐飲', '2026-12-21T09:02:00')",
                (new_et_id,),
            )
            conn.execute(
                "INSERT INTO trip_links (entry_tx_id, exit_tx_id, link_type, created_at) VALUES (?, ?, 'manual', '2026-12-21T09:03:00')",
                (old_et_id, new_et_id),
            )

            b1_bk = log_sync(conn, bk_acc, "中華郵政（郵局）", "success", 1, 0, "舊批次郵局")
            b2_bk = log_sync(conn, bk_acc, "中華郵政（郵局）", "success", 1, 0, "新批次郵局")
            insert_bank_transactions(
                conn,
                bk_acc,
                [
                    {
                        "tx_date": "2026-12-01",
                        "tx_datetime": "2026-12-01 10:00:00",
                        "summary": "郵務支付",
                        "withdrawal": "100",
                        "deposit": "0",
                        "amount": "-100",
                        "balance_after": "1000",
                        "branch_code": "003107",
                        "remark": "票品",
                        "dedup_hash": "bk_old_1",
                    }
                ],
                sync_log_id=b1_bk,
            )
            insert_bank_transactions(
                conn,
                bk_acc,
                [
                    {
                        "tx_date": "2026-12-21",
                        "tx_datetime": "2026-12-21 10:00:00",
                        "summary": "愛金卡",
                        "withdrawal": "50",
                        "deposit": "0",
                        "amount": "-50",
                        "balance_after": "950",
                        "tx_seq": "0261221000123",
                        "remark": "電支消費",
                        "dedup_hash": "bk_new_2",
                    }
                ],
                sync_log_id=b2_bk,
            )

            b1_sec = log_sync(conn, sec_acc, "永豐金證券", "success", 2, 0, "舊批次證券")
            b2_sec = log_sync(conn, sec_acc, "永豐金證券", "success", 2, 0, "新批次證券")
            upsert_securities_positions(
                conn,
                sec_acc,
                [{"code": "0050", "quantity_shares": 1000, "last_price": "190"}],
                sync_log_id=b2_sec,
            )
            upsert_securities_settlements(
                conn,
                sec_acc,
                [{"settle_day": "2026-12-23", "amount": "190000", "slot": "T+2"}],
                sync_log_id=b2_sec,
            )
            insert_securities_trades(
                conn,
                sec_acc,
                [{"trade_date": "2026-12-01", "trade_datetime": "2026-12-01 09:05:00", "code": "0050", "action": "Buy", "dedup_hash": "tr_old_1"}],
                sync_log_id=b1_sec,
            )
            insert_securities_trades(
                conn,
                sec_acc,
                [{"trade_date": "2026-12-21", "trade_datetime": "2026-12-21 09:05:00", "code": "2330", "action": "Buy", "dedup_hash": "tr_new_2"}],
                sync_log_id=b2_sec,
            )
            insert_securities_profit_loss(
                conn,
                sec_acc,
                [{"trade_date": "2026-12-01", "code": "0050", "pnl": "1000", "dedup_hash": "pl_old_1"}],
                sync_log_id=b1_sec,
            )
            insert_securities_profit_loss(
                conn,
                sec_acc,
                [{"trade_date": "2026-12-21", "code": "2330", "pnl": "2500", "dedup_hash": "pl_new_2"}],
                sync_log_id=b2_sec,
            )

            # 執行刪除 b2_et, b2_bk, b2_sec
            for target_id in (b2_et, b2_bk, b2_sec):
                sl = _get_sync_log(conn, target_id)
                assert sl is not None
                mode, matches = find_matching_rows(conn, sl, window_seconds=5)
                assert mode == "exact_sync_log_id", f"預期 exact_sync_log_id，實際 {mode}"
                delete_sync_batch(conn, target_id, matches, keep_log=False)

            assert conn.execute("SELECT COUNT(*) FROM e_ticket_transactions WHERE dedup_hash='et_old_1'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM e_ticket_transactions WHERE dedup_hash='et_new_2'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM transaction_overrides WHERE tx_id=?", (old_et_id,)).fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM transaction_overrides WHERE tx_id=?", (new_et_id,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM transaction_edit_history WHERE tx_id=?", (new_et_id,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM trip_links").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='bk_old_1'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='bk_new_2'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM securities_positions").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM securities_settlements").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM securities_trades WHERE dedup_hash='tr_old_1'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM securities_trades WHERE dedup_hash='tr_new_2'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM securities_profit_loss WHERE dedup_hash='pl_old_1'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM securities_profit_loss WHERE dedup_hash='pl_new_2'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM sync_logs WHERE id IN (?, ?, ?)", (b1_et, b1_bk, b1_sec)).fetchone()[0] == 3
            assert conn.execute("SELECT COUNT(*) FROM sync_logs WHERE id IN (?, ?, ?)", (b2_et, b2_bk, b2_sec)).fetchone()[0] == 0
            print("[PASS] 情境 A：精準 sync_log_id 刪除（6 表＋子表），舊批次完全不受影響")

            # --- 情境 B：舊版無 sync_log_id 紀錄的時間窗備援刪除 ---
            legacy_ts = "2026-11-15T12:00:00"
            old_ts = "2026-11-15T11:58:00"
            conn.execute(
                """
                INSERT INTO bank_transactions (
                    account_id, tx_date, tx_datetime, summary, dedup_hash, created_at, sync_log_id
                ) VALUES (?, '2026-11-15', '2026-11-15 11:58:00', '舊紀錄', 'lg_old', ?, NULL)
                """,
                (bk_acc, old_ts),
            )
            conn.execute(
                """
                INSERT INTO bank_transactions (
                    account_id, tx_date, tx_datetime, summary, dedup_hash, created_at, sync_log_id
                ) VALUES (?, '2026-11-15', '2026-11-15 12:00:01', '目標紀錄', 'lg_target', ?, NULL)
                """,
                (bk_acc, "2026-11-15T12:00:01"),
            )
            conn.execute(
                """
                INSERT INTO bank_transactions (
                    account_id, tx_date, tx_datetime, summary, dedup_hash, created_at, sync_log_id
                ) VALUES (?, '2026-11-15', '2026-11-15 12:00:00', '他行紀錄', 'lg_other_bank', ?, NULL)
                """,
                (bk_acc2, legacy_ts),
            )
            cur = conn.execute(
                """
                INSERT INTO sync_logs (
                    account_id, institution_name, status, inserted_count, skipped_count, message, synced_at
                ) VALUES (?, '中華郵政（郵局）', 'success', 1, 0, '舊版郵局同步', ?)
                """,
                (bk_acc, legacy_ts),
            )
            lg_id = int(cur.lastrowid)
            lg_sl = _get_sync_log(conn, lg_id)
            assert lg_sl is not None
            lg_mode, lg_matches = find_matching_rows(conn, lg_sl, window_seconds=5)
            assert lg_mode == "legacy_window_±5s", f"預期 legacy_window_±5s，實際 {lg_mode}"
            delete_sync_batch(conn, lg_id, lg_matches, keep_log=False)

            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='lg_old'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='lg_target'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM bank_transactions WHERE dedup_hash='lg_other_bank'").fetchone()[0] == 1
            print("[PASS] 情境 B：舊版時間窗 ±5s 備援刪除，舊紀錄與他行紀錄完全不受影響")

    print("\n✅ 測試模式全部通過（使用暫存 DB，未更動正式資料庫）。")


def main() -> None:
    from core.db import TEST_DB_PATH, enable_test_mode, is_test_db_path, is_test_mode

    parser = argparse.ArgumentParser(description="刪除 BankDataCollector 單次／單一機構的同步紀錄")
    parser.add_argument("--db", default=None, help="資料庫路徑（未指定時依正式／測試模式自動切換）")
    parser.add_argument("--test", action="store_true", help="啟用全局測試模式（操作 data/bank_collector_test.db）")
    parser.add_argument("--list", action="store_true", help="僅列出近期同步紀錄")
    parser.add_argument("--sync-id", type=int, default=None, help="指定要刪除的 sync_logs.id")
    parser.add_argument("--institution", default="", help="依機構名稱關鍵字篩選列表")
    parser.add_argument("--account-id", type=int, default=None, help="依帳戶 ID 篩選列表")
    parser.add_argument("--limit", type=int, default=20, help="列出筆數上限（預設 20）")
    parser.add_argument(
        "--window-seconds",
        type=int,
        default=5,
        help="舊版無 sync_log_id 紀錄的時間窗容許秒數（預設 ±5 秒）",
    )
    parser.add_argument("--dry-run", action="store_true", help="僅預覽，不實際刪除")
    parser.add_argument("--keep-log", action="store_true", help="保留 sync_logs 紀錄列，只刪除明細資料")
    parser.add_argument("--yes", action="store_true", help="略過互動確認直接執行刪除")
    parser.add_argument("--self-test", action="store_true", help="在暫存資料庫執行自我測試（不碰觸正式資料）")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return

    if args.test:
        enable_test_mode()
    db_path = Path(args.db) if args.db else (TEST_DB_PATH if is_test_mode() else DEFAULT_DB_PATH)
    if is_test_mode() or is_test_db_path(db_path):
        print(f"[TEST MODE] 目前使用測試資料庫：{db_path}（不會異動正式資料）")
    init_db(db_path)

    with get_connection(db_path) as conn:
        if args.list:
            logs = _fetch_sync_logs(
                conn,
                limit=args.limit,
                institution=args.institution,
                account_id=args.account_id,
            )
            _print_sync_list(conn, logs, window_seconds=args.window_seconds)
            return

        target_id = args.sync_id
        if target_id is None:
            logs = _fetch_sync_logs(
                conn,
                limit=args.limit,
                institution=args.institution,
                account_id=args.account_id,
            )
            _print_sync_list(conn, logs, window_seconds=args.window_seconds)
            if not logs:
                return
            try:
                raw_choice = input("\n請輸入要刪除的同步紀錄 ID（直接按 Enter 取消）：").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n已取消，未刪除任何資料。")
                return
            if not raw_choice:
                print("已取消，未刪除任何資料。")
                return
            if not raw_choice.isdigit():
                print("ID 格式錯誤，已取消。")
                return
            target_id = int(raw_choice)

        sync_log = _get_sync_log(conn, target_id)
        if sync_log is None:
            print(f"找不到 sync_logs.id = {target_id}。")
            return

        mode, matches = find_matching_rows(conn, sync_log, window_seconds=args.window_seconds)
        _print_preview(conn, sync_log, mode, matches, keep_log=args.keep_log)

        if args.dry_run:
            print("\n（預覽模式，未刪除任何資料。）")
            return

        if not args.yes:
            expected = str(sync_log["id"])
            try:
                confirm = input(f"\n⚠️ 此操作無法復原。請輸入該次同步 ID ({expected}) 以確認刪除：").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n已取消，未刪除任何資料。")
                return
            if confirm != expected:
                print("輸入不符，已中止操作，未刪除任何資料。")
                return

        deleted = delete_sync_batch(conn, target_id, matches, keep_log=args.keep_log)

    print("\n已完成刪除（其他舊有同步紀錄不受影響）：")
    for tbl, cnt in deleted.items():
        if cnt > 0:
            print(f"  - {tbl}：{cnt} 筆")


if __name__ == "__main__":
    main()
