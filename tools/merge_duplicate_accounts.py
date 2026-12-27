"""合併因遮罩尾碼長度變更（例如末 4 碼改為末 5 碼）產生的重複帳戶與重複交易明細。

預設為唯讀預覽（--dry-run）；加上 --apply 會先建立資料庫備份再執行合併／去重。
- 合併重複帳戶時改以交易內容指紋比對，避免因 dedup_hash 含 account_id 或 masked_no 而產生重複明細。
- 加上 --dedup-tx 可單獨清理「同一帳戶內」已產生的重複銀行交易明細（保留最早寫入且含原 account_id 雜湊的那筆）。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db import (  # noqa: E402
    DEFAULT_DB_PATH,
    _extract_trailing_digits,
    backup_database,
    get_connection,
)


def _norm_acct_for_fp(value: object) -> str:
    """正規化帳號供指紋比對（純數字或含 * 遮罩帳號去除前導 0，避免補零前後無法配對）。"""
    s = str(value or "").strip()
    if s and all(ch.isdigit() or ch == "*" for ch in s):
        stripped = s.lstrip("0")
        return stripped or "0"
    return s


def _bank_tx_fingerprint(row: sqlite3.Row) -> tuple[str, ...]:
    """忽略 account_id / masked_no / dedup_hash 的交易內容指紋。"""
    return (
        str(row["tx_datetime"] or "").strip(),
        str(row["summary"] or "").replace(" ", "").replace("\u3000", "").strip(),
        str(row["withdrawal"] or "").strip(),
        str(row["deposit"] or "").strip(),
        "" if row["balance_after"] is None else str(row["balance_after"]).strip(),
        _norm_acct_for_fp(row["counterparty_account"]),
        str(row["remark"] or "").strip(),
        str(row["memo"] or "").strip(),
        str(row["check_no"] or "").strip(),
    )


def find_duplicate_pairs(conn: sqlite3.Connection) -> list[tuple[sqlite3.Row, sqlite3.Row]]:
    """找出同一機構與類型下，尾碼存在包含關係的 (舊短尾碼帳戶, 新長尾碼帳戶) 配對。"""
    rows = conn.execute(
        """
        SELECT a.id, a.institution_id, i.code AS inst_code, i.name AS inst_name,
               a.account_type, a.alias, a.masked_no, a.last_balance, a.last_synced_at,
               (SELECT COUNT(*) FROM bank_transactions bt WHERE bt.account_id = a.id) AS bt_cnt,
               (SELECT COUNT(*) FROM e_ticket_transactions et WHERE et.account_id = a.id) AS et_cnt,
               (SELECT COUNT(*) FROM sync_logs sl WHERE sl.account_id = a.id) AS sl_cnt
        FROM accounts a
        JOIN institutions i ON i.id = a.institution_id
        ORDER BY a.institution_id, a.account_type, a.id
        """
    ).fetchall()

    by_group: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for r in rows:
        key = (int(r["institution_id"]), str(r["account_type"]))
        by_group.setdefault(key, []).append(r)

    pairs: list[tuple[sqlite3.Row, sqlite3.Row]] = []
    used_ids: set[int] = set()
    for group in by_group.values():
        sorted_group = sorted(
            group,
            key=lambda r: (len(_extract_trailing_digits(str(r["masked_no"] or ""))), int(r["id"])),
        )
        for i, shorter in enumerate(sorted_group):
            s_id = int(shorter["id"])
            if s_id in used_ids:
                continue
            s_digits = _extract_trailing_digits(str(shorter["masked_no"] or ""))
            if len(s_digits) < 4:
                continue
            matches: list[sqlite3.Row] = []
            for longer in sorted_group[i + 1 :]:
                l_id = int(longer["id"])
                if l_id in used_ids:
                    continue
                l_digits = _extract_trailing_digits(str(longer["masked_no"] or ""))
                if len(l_digits) > len(s_digits) and l_digits.endswith(s_digits):
                    matches.append(longer)
            if len(matches) == 1:
                pairs.append((shorter, matches[0]))
                used_ids.add(s_id)
                used_ids.add(int(matches[0]["id"]))
    return pairs


def _fetch_bank_tx_rows(conn: sqlite3.Connection, account_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, dedup_hash, tx_datetime, summary, withdrawal, deposit,
               balance_after, counterparty_account, remark, memo, check_no,
               user_note, created_at
        FROM bank_transactions
        WHERE account_id = ?
        ORDER BY id ASC
        """,
        (account_id,),
    ).fetchall()


def find_duplicate_bank_tx_ids(
    conn: sqlite3.Connection,
) -> dict[int, tuple[str, str, list[int], dict[int, str]]]:
    """找出同一帳戶內內容完全相同的重複銀行交易（保留 id 最小的一筆，並升級其 dedup_hash 為最新一筆）。

    回傳：{account_id: (alias, masked_no, [待刪除 tx_id, ...], {keep_id: newest_dedup_hash})}
    """
    accounts = conn.execute(
        """
        SELECT id, alias, masked_no
        FROM accounts
        WHERE account_type = 'bank'
        ORDER BY id ASC
        """
    ).fetchall()
    result: dict[int, tuple[str, str, list[int], dict[int, str]]] = {}
    for acc in accounts:
        acc_id = int(acc["id"])
        rows = _fetch_bank_tx_rows(conn, acc_id)
        seen: dict[tuple[str, ...], tuple[int, str]] = {}
        dup_ids: list[int] = []
        hash_updates: dict[int, str] = {}
        for r in rows:
            fp = _bank_tx_fingerprint(r)
            cur_id = int(r["id"])
            cur_hash = str(r["dedup_hash"] or "").strip()
            if fp in seen:
                keep_id, keep_hash = seen[fp]
                dup_ids.append(cur_id)
                if cur_hash and cur_hash != keep_hash:
                    hash_updates[keep_id] = cur_hash
                    seen[fp] = (keep_id, cur_hash)
            else:
                seen[fp] = (cur_id, cur_hash)
        if dup_ids:
            result[acc_id] = (str(acc["alias"]), str(acc["masked_no"]), dup_ids, hash_updates)
    return result


def merge_pair(conn: sqlite3.Connection, keep: sqlite3.Row, dup: sqlite3.Row) -> dict[str, int]:
    keep_id = int(keep["id"])
    dup_id = int(dup["id"])

    # 1. bank_transactions：以內容指紋多重集合（Counter）比對，避免因 dedup_hash 含舊 account_id/masked_no 而重複
    keep_bts = _fetch_bank_tx_rows(conn, keep_id)
    keep_bt_hashes = {str(r["dedup_hash"]) for r in keep_bts}
    keep_bt_counts = Counter(_bank_tx_fingerprint(r) for r in keep_bts)
    dup_bts = _fetch_bank_tx_rows(conn, dup_id)
    moved_bt = 0
    deleted_bt = 0
    for r in dup_bts:
        fp = _bank_tx_fingerprint(r)
        if str(r["dedup_hash"]) in keep_bt_hashes or keep_bt_counts[fp] > 0:
            conn.execute("DELETE FROM bank_transactions WHERE id = ?", (int(r["id"]),))
            if keep_bt_counts[fp] > 0:
                keep_bt_counts[fp] -= 1
            deleted_bt += 1
        else:
            conn.execute(
                "UPDATE bank_transactions SET account_id = ? WHERE id = ?",
                (keep_id, int(r["id"])),
            )
            keep_bt_hashes.add(str(r["dedup_hash"]))
            moved_bt += 1

    # 2. e_ticket_transactions：搬移非重複交易，刪除重複交易
    existing_et_hashes = {
        r["dedup_hash"]
        for r in conn.execute(
            "SELECT dedup_hash FROM e_ticket_transactions WHERE account_id = ?",
            (keep_id,),
        ).fetchall()
    }
    dup_ets = conn.execute(
        "SELECT id, dedup_hash FROM e_ticket_transactions WHERE account_id = ?",
        (dup_id,),
    ).fetchall()
    moved_et = 0
    deleted_et = 0
    for r in dup_ets:
        if r["dedup_hash"] in existing_et_hashes:
            conn.execute("DELETE FROM e_ticket_transactions WHERE id = ?", (int(r["id"]),))
            deleted_et += 1
        else:
            conn.execute(
                "UPDATE e_ticket_transactions SET account_id = ? WHERE id = ?",
                (keep_id, int(r["id"])),
            )
            moved_et += 1

    # 3. sync_logs：改指向原帳戶，保留完整同步歷史
    cur_sl = conn.execute(
        "UPDATE sync_logs SET account_id = ? WHERE account_id = ?",
        (keep_id, dup_id),
    )
    moved_sl = cur_sl.rowcount

    # 4. 其他關聯表
    conn.execute("DELETE FROM account_display_order WHERE account_id = ?", (dup_id,))

    # 5. 先刪除重複帳戶（釋放 UNIQUE(institution_id, account_type, masked_no) 鍵值），再更新原帳戶遮罩帳號
    conn.execute("DELETE FROM accounts WHERE id = ?", (dup_id,))

    # 6. 更新原帳戶遮罩帳號為較長版本（保留原 alias），並採用較新的餘額與同步時間
    keep_ts = str(keep["last_synced_at"] or "")
    dup_ts = str(dup["last_synced_at"] or "")
    new_balance = dup["last_balance"] if dup_ts >= keep_ts else keep["last_balance"]
    new_ts = dup["last_synced_at"] if dup_ts >= keep_ts else keep["last_synced_at"]
    conn.execute(
        """
        UPDATE accounts
        SET masked_no = ?, last_balance = ?, last_synced_at = ?
        WHERE id = ?
        """,
        (str(dup["masked_no"]), new_balance, new_ts, keep_id),
    )

    return {
        "moved_bt": moved_bt,
        "deleted_bt": deleted_bt,
        "moved_et": moved_et,
        "deleted_et": deleted_et,
        "moved_sl": moved_sl,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="合併重複帳戶並清理因雜湊欄位不同產生的重複銀行交易")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="資料庫路徑")
    parser.add_argument("--apply", action="store_true", help="實際寫入（預設為唯讀預覽）")
    parser.add_argument("--dedup-tx", action="store_true", help="清理同一帳戶內內容完全相同的重複銀行交易")
    args = parser.parse_args()

    db_path = args.db.resolve()
    if not db_path.exists():
        print(f"找不到資料庫：{db_path}")
        sys.exit(1)

    with get_connection(db_path) as conn:
        pairs = find_duplicate_pairs(conn)
        dup_tx_map = find_duplicate_bank_tx_ids(conn) if args.dedup_tx or not pairs else {}

        if not pairs and not dup_tx_map:
            print("未發現需要合併的重複帳戶或重複銀行交易明細。")
            return

        if pairs:
            print(f"發現 {len(pairs)} 組重複帳戶配對：")
            for keep, dup in pairs:
                print(
                    f"  - [{keep['inst_code']} {keep['inst_name']}] "
                    f"保留 id={keep['id']} alias={keep['alias']!r} ({keep['masked_no']}, "
                    f"bal={keep['last_balance']}, bt={keep['bt_cnt']}, sl={keep['sl_cnt']}) "
                    f"← 合併刪除 id={dup['id']} alias={dup['alias']!r} ({dup['masked_no']}, "
                    f"bal={dup['last_balance']}, bt={dup['bt_cnt']}, sl={dup['sl_cnt']})"
                )

        if dup_tx_map:
            print(f"\n發現 {len(dup_tx_map)} 個帳戶有內容重複的銀行交易明細（保留最早寫入 id 較小的一筆，並升級 dedup_hash）：")
            for acc_id, (alias, masked_no, dup_ids, hash_updates) in dup_tx_map.items():
                print(
                    f"  - id={acc_id} alias={alias!r} ({masked_no})："
                    f"將刪除 {len(dup_ids)} 筆重複明細、升級 {len(hash_updates)} 筆 dedup_hash"
                )

    if not args.apply:
        print("\n（目前為 --dry-run 唯讀預覽，未修改資料庫；加上 --apply 才會備份並執行）")
        return

    backup_path = backup_database(db_path, tag="before_dedup_accounts")
    print(f"\n已建立備份：{backup_path}")

    with get_connection(db_path) as conn:
        pairs = find_duplicate_pairs(conn)
        for keep, dup in pairs:
            stats = merge_pair(conn, keep, dup)
            print(
                f"已合併 id={keep['id']} ← id={dup['id']}："
                f"搬移銀行交易 {stats['moved_bt']} 筆（刪除重複 {stats['deleted_bt']} 筆）、"
                f"搬移票證交易 {stats['moved_et']} 筆（刪除重複 {stats['deleted_et']} 筆）、"
                f"改指向同步紀錄 {stats['moved_sl']} 筆。"
            )

        if args.dedup_tx or not pairs:
            dup_tx_map = find_duplicate_bank_tx_ids(conn)
            for acc_id, (alias, masked_no, dup_ids, hash_updates) in dup_tx_map.items():
                conn.executemany(
                    "DELETE FROM bank_transactions WHERE id = ?",
                    [(tid,) for tid in dup_ids],
                )
                if hash_updates:
                    conn.executemany(
                        "UPDATE bank_transactions SET dedup_hash = ? WHERE id = ?",
                        [(new_hash, keep_id) for keep_id, new_hash in hash_updates.items()],
                    )
                remaining_tx = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM bank_transactions WHERE account_id = ?",
                    (acc_id,),
                ).fetchone()["cnt"]
                print(
                    f"已清理帳戶 id={acc_id} ({alias}, {masked_no})："
                    f"刪除重複明細 {len(dup_ids)} 筆、升級 dedup_hash {len(hash_updates)} 筆，剩餘 {remaining_tx} 筆。"
                )

        remaining = conn.execute("SELECT COUNT(*) AS cnt FROM accounts").fetchone()["cnt"]
        print(f"完成！目前帳戶總數：{remaining}")


if __name__ == "__main__":
    main()
