"""SQLite 資料庫結構版本管理與遷移（使用內建 PRAGMA user_version）。

設計原則：
- 集中存放所有版本升級／回填邏輯，避免 `core/db.py` 夾雜大量歷史遷移程式碼。
- 若舊資料庫版本小於 `SCHEMA_VERSION`，會先自動建立備份（當傳入 `backup_fn` 且非全新空庫時）再依序執行遷移。
- 若資料庫版本高於程式碼支援的 `SCHEMA_VERSION`，直接拋出錯誤以防降版寫壞資料。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

SCHEMA_VERSION = 6

MigrationFn = Callable[[sqlite3.Connection], None]


def get_schema_version(conn: sqlite3.Connection) -> int:
    """讀取資料庫目前的 `PRAGMA user_version` 版本號。"""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    """寫入資料庫的 `PRAGMA user_version` 版本號。"""
    conn.execute(f"PRAGMA user_version = {int(version)}")


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        row[1]
        for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    }


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _create_all_indexes(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_accounts_key_hash ON accounts (institution_id, account_type, account_key_hash);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_key_hash_unique
            ON accounts (institution_id, account_type, currency, account_key_hash)
            WHERE account_key_hash IS NOT NULL AND account_key_hash != '';
        CREATE INDEX IF NOT EXISTS idx_etx_account_dt ON e_ticket_transactions (account_id, tx_datetime DESC);
        CREATE INDEX IF NOT EXISTS idx_etx_sync_log ON e_ticket_transactions (sync_log_id);
        CREATE INDEX IF NOT EXISTS idx_btx_account_dt ON bank_transactions (account_id, tx_datetime DESC);
        CREATE INDEX IF NOT EXISTS idx_btx_sync_log ON bank_transactions (sync_log_id);
        CREATE INDEX IF NOT EXISTS idx_tx_hist_tx_id ON transaction_edit_history (tx_id);
        CREATE INDEX IF NOT EXISTS idx_sync_logs_time ON sync_logs (synced_at DESC);
        CREATE INDEX IF NOT EXISTS idx_sec_trades_account_dt ON securities_trades (account_id, trade_date DESC);
        CREATE INDEX IF NOT EXISTS idx_sec_pl_account_dt ON securities_profit_loss (account_id, trade_date DESC);
        CREATE INDEX IF NOT EXISTS idx_sec_settle_account_day ON securities_settlements (account_id, settle_day DESC);
        """
    )


def _migrate_v1_legacy_columns(conn: sqlite3.Connection) -> None:
    """v1：補齊舊版交易表結構化欄位、各同步表 `sync_log_id`、`meta_json` 與 `categories.group_name`。"""
    if _table_exists(conn, "bank_transactions"):
        bank_cols = _table_columns(conn, "bank_transactions")
        for col_name, col_def in (
            ("counterparty_bank_code", "TEXT NOT NULL DEFAULT ''"),
            ("counterparty_bank_name", "TEXT NOT NULL DEFAULT ''"),
            ("counterparty_account", "TEXT NOT NULL DEFAULT ''"),
            ("counterparty_name", "TEXT NOT NULL DEFAULT ''"),
            ("branch_code", "TEXT NOT NULL DEFAULT ''"),
            ("check_no", "TEXT NOT NULL DEFAULT ''"),
            ("machine_bank_code", "TEXT NOT NULL DEFAULT ''"),
            ("machine_id", "TEXT NOT NULL DEFAULT ''"),
            ("fee", "TEXT NOT NULL DEFAULT '0'"),
            ("tx_seq", "TEXT NOT NULL DEFAULT ''"),
            ("user_note", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in bank_cols:
                conn.execute(f"ALTER TABLE bank_transactions ADD COLUMN {col_name} {col_def}")

    for tbl_name in (
        "e_ticket_transactions",
        "bank_transactions",
        "securities_positions",
        "securities_settlements",
        "securities_profit_loss",
        "securities_trades",
    ):
        if _table_exists(conn, tbl_name) and "sync_log_id" not in _table_columns(conn, tbl_name):
            conn.execute(f"ALTER TABLE {tbl_name} ADD COLUMN sync_log_id INTEGER")

    if _table_exists(conn, "transaction_overrides") and "meta_json" not in _table_columns(conn, "transaction_overrides"):
        conn.execute(
            "ALTER TABLE transaction_overrides ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'"
        )

    if _table_exists(conn, "categories") and "group_name" not in _table_columns(conn, "categories"):
        conn.execute(
            "ALTER TABLE categories ADD COLUMN group_name TEXT NOT NULL DEFAULT 'expense'"
        )


def _migrate_v2_account_key_hash_and_indexes(conn: sqlite3.Connection) -> None:
    """v2：補齊 `accounts.account_key_hash` 與所有常用查詢索引。"""
    if _table_exists(conn, "accounts") and "account_key_hash" not in _table_columns(conn, "accounts"):
        conn.execute("ALTER TABLE accounts ADD COLUMN account_key_hash TEXT")

    if _table_exists(conn, "accounts"):
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_accounts_key_hash "
            "ON accounts (institution_id, account_type, account_key_hash)"
        )


def _rebuild_table(
    conn: sqlite3.Connection,
    table_name: str,
    create_sql: str,
    columns: tuple[str, ...],
    select_exprs: tuple[str, ...],
) -> None:
    """安全重建 SQLite 資料表以補齊 FK / 修改 UNIQUE 約束（保留原 id 與資料）。"""
    if not _table_exists(conn, table_name):
        return
    tmp_name = f"{table_name}__v3_new"
    conn.execute(f"DROP TABLE IF EXISTS {tmp_name}")
    conn.execute(create_sql.replace(f"CREATE TABLE {table_name} ", f"CREATE TABLE {tmp_name} ", 1))
    cols_sql = ", ".join(columns)
    exprs_sql = ", ".join(select_exprs)
    conn.execute(
        f"INSERT INTO {tmp_name} ({cols_sql}) SELECT {exprs_sql} FROM {table_name}"
    )
    conn.execute(f"DROP TABLE {table_name}")
    conn.execute(f"ALTER TABLE {tmp_name} RENAME TO {table_name}")


def _migrate_v3_rebuild_fks_and_constraints(conn: sqlite3.Connection) -> None:
    """v3：重建 6 張同步明細表補齊 `sync_log_id` 外鍵、修正 `bank_transactions` 複合唯一鍵並移除舊表 `category_rules`。"""
    prev_fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        # 將任何已不存在於 sync_logs 的孤兒 sync_log_id 轉為 NULL（符合 ON DELETE SET NULL 語意）
        sync_log_null_expr = (
            "CASE WHEN sync_log_id IS NOT NULL AND EXISTS "
            "(SELECT 1 FROM sync_logs sl WHERE sl.id = sync_log_id) "
            "THEN sync_log_id ELSE NULL END"
        )

        # 1. e_ticket_transactions
        etx_cols = (
            "id", "account_id", "tx_datetime", "tx_type", "amount", "balance_after",
            "raw_description", "merchant_name", "location", "category",
            "is_internal_transfer", "extra_json", "dedup_hash", "created_at", "sync_log_id",
        )
        _rebuild_table(
            conn,
            "e_ticket_transactions",
            """
            CREATE TABLE e_ticket_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                tx_datetime TEXT NOT NULL,
                tx_type TEXT NOT NULL,
                amount TEXT NOT NULL,
                balance_after TEXT,
                raw_description TEXT NOT NULL,
                merchant_name TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '尚未分類',
                is_internal_transfer INTEGER NOT NULL DEFAULT 0,
                extra_json TEXT NOT NULL DEFAULT '{}',
                dedup_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                sync_log_id INTEGER,
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (sync_log_id) REFERENCES sync_logs(id) ON DELETE SET NULL
            )
            """,
            etx_cols,
            etx_cols[:-1] + (sync_log_null_expr,),
        )

        # 2. bank_transactions（UNIQUE 改為 account_id + dedup_hash）
        btx_cols = (
            "id", "account_id", "tx_date", "tx_datetime", "summary", "reversal_mark",
            "withdrawal", "deposit", "amount", "balance_after", "remark", "memo",
            "counterparty_bank_code", "counterparty_bank_name", "counterparty_account",
            "counterparty_name", "branch_code", "check_no", "machine_bank_code",
            "machine_id", "fee", "tx_seq", "category", "is_internal_transfer",
            "raw_json", "user_note", "dedup_hash", "created_at", "sync_log_id",
        )
        _rebuild_table(
            conn,
            "bank_transactions",
            """
            CREATE TABLE bank_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                tx_date TEXT NOT NULL,
                tx_datetime TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                reversal_mark TEXT NOT NULL DEFAULT '',
                withdrawal TEXT NOT NULL DEFAULT '0',
                deposit TEXT NOT NULL DEFAULT '0',
                amount TEXT NOT NULL DEFAULT '0',
                balance_after TEXT,
                remark TEXT NOT NULL DEFAULT '',
                memo TEXT NOT NULL DEFAULT '',
                counterparty_bank_code TEXT NOT NULL DEFAULT '',
                counterparty_bank_name TEXT NOT NULL DEFAULT '',
                counterparty_account TEXT NOT NULL DEFAULT '',
                counterparty_name TEXT NOT NULL DEFAULT '',
                branch_code TEXT NOT NULL DEFAULT '',
                check_no TEXT NOT NULL DEFAULT '',
                machine_bank_code TEXT NOT NULL DEFAULT '',
                machine_id TEXT NOT NULL DEFAULT '',
                fee TEXT NOT NULL DEFAULT '0',
                tx_seq TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '尚未分類',
                is_internal_transfer INTEGER NOT NULL DEFAULT 0,
                raw_json TEXT NOT NULL DEFAULT '{}',
                user_note TEXT NOT NULL DEFAULT '',
                dedup_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                sync_log_id INTEGER,
                UNIQUE(account_id, dedup_hash),
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (sync_log_id) REFERENCES sync_logs(id) ON DELETE SET NULL
            )
            """,
            btx_cols,
            btx_cols[:-1] + (sync_log_null_expr,),
        )

        # 3. securities_positions
        sp_cols = (
            "id", "account_id", "code", "direction", "quantity_shares", "avg_price",
            "last_price", "pnl", "yd_quantity", "cond", "snapshot_at", "sync_log_id",
        )
        _rebuild_table(
            conn,
            "securities_positions",
            """
            CREATE TABLE securities_positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                code TEXT NOT NULL,
                direction TEXT NOT NULL DEFAULT 'Buy',
                quantity_shares INTEGER NOT NULL DEFAULT 0,
                avg_price TEXT NOT NULL DEFAULT '0',
                last_price TEXT NOT NULL DEFAULT '0',
                pnl TEXT NOT NULL DEFAULT '0',
                yd_quantity INTEGER NOT NULL DEFAULT 0,
                cond TEXT NOT NULL DEFAULT 'Cash',
                snapshot_at TEXT NOT NULL,
                sync_log_id INTEGER,
                UNIQUE(account_id, code, cond),
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (sync_log_id) REFERENCES sync_logs(id) ON DELETE SET NULL
            )
            """,
            sp_cols,
            sp_cols[:-1] + (sync_log_null_expr,),
        )

        # 4. securities_settlements
        ss_cols = ("id", "account_id", "settle_day", "amount", "slot", "synced_at", "sync_log_id")
        _rebuild_table(
            conn,
            "securities_settlements",
            """
            CREATE TABLE securities_settlements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                settle_day TEXT NOT NULL,
                amount TEXT NOT NULL DEFAULT '0',
                slot TEXT NOT NULL,
                synced_at TEXT NOT NULL,
                sync_log_id INTEGER,
                UNIQUE(account_id, settle_day, slot),
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (sync_log_id) REFERENCES sync_logs(id) ON DELETE SET NULL
            )
            """,
            ss_cols,
            ss_cols[:-1] + (sync_log_null_expr,),
        )

        # 5. securities_profit_loss
        spl_cols = (
            "id", "account_id", "trade_date", "code", "seqno", "dseq", "quantity",
            "price", "pnl", "pr_ratio", "cond", "fee", "tax", "cost",
            "dedup_hash", "raw_json", "synced_at", "sync_log_id",
        )
        _rebuild_table(
            conn,
            "securities_profit_loss",
            """
            CREATE TABLE securities_profit_loss (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                trade_date TEXT NOT NULL,
                code TEXT NOT NULL,
                seqno TEXT NOT NULL DEFAULT '',
                dseq TEXT NOT NULL DEFAULT '',
                quantity INTEGER NOT NULL DEFAULT 0,
                price TEXT NOT NULL DEFAULT '0',
                pnl TEXT NOT NULL DEFAULT '0',
                pr_ratio TEXT NOT NULL DEFAULT '0',
                cond TEXT NOT NULL DEFAULT 'Cash',
                fee TEXT NOT NULL DEFAULT '0',
                tax TEXT NOT NULL DEFAULT '0',
                cost TEXT NOT NULL DEFAULT '0',
                dedup_hash TEXT NOT NULL UNIQUE,
                raw_json TEXT NOT NULL DEFAULT '{}',
                synced_at TEXT NOT NULL,
                sync_log_id INTEGER,
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (sync_log_id) REFERENCES sync_logs(id) ON DELETE SET NULL
            )
            """,
            spl_cols,
            spl_cols[:-1] + (sync_log_null_expr,),
        )

        # 6. securities_trades
        st_cols = (
            "id", "account_id", "trade_date", "trade_datetime", "code", "action",
            "quantity_shares", "price", "amount", "order_no", "deal_seq",
            "order_type", "cond", "dedup_hash", "raw_json", "synced_at", "sync_log_id",
        )
        _rebuild_table(
            conn,
            "securities_trades",
            """
            CREATE TABLE securities_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                trade_date TEXT NOT NULL,
                trade_datetime TEXT NOT NULL,
                code TEXT NOT NULL,
                action TEXT NOT NULL,
                quantity_shares INTEGER NOT NULL DEFAULT 0,
                price TEXT NOT NULL DEFAULT '0',
                amount TEXT NOT NULL DEFAULT '0',
                order_no TEXT NOT NULL DEFAULT '',
                deal_seq TEXT NOT NULL DEFAULT '',
                order_type TEXT NOT NULL DEFAULT '',
                cond TEXT NOT NULL DEFAULT 'Cash',
                dedup_hash TEXT NOT NULL UNIQUE,
                raw_json TEXT NOT NULL DEFAULT '{}',
                synced_at TEXT NOT NULL,
                sync_log_id INTEGER,
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (sync_log_id) REFERENCES sync_logs(id) ON DELETE SET NULL
            )
            """,
            st_cols,
            st_cols[:-1] + (sync_log_null_expr,),
        )

        # 7. 移除已停用的舊版 category_rules 表
        conn.execute("DROP TABLE IF EXISTS category_rules")

        # 8. 重建所有查詢與部分唯一索引
        _create_all_indexes(conn)

        # 9. 嚴格驗證外鍵完整性
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            sample = ", ".join(f"{r[0]}(rowid={r[1]})->{r[2]}" for r in fk_errors[:5])
            raise RuntimeError(f"v3 外鍵完整性驗證失敗（共 {len(fk_errors)} 筆）：{sample}")
    finally:
        if prev_fk:
            conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_v4_bank_actual_merchant_fields(conn: sqlite3.Connection) -> None:
    """v4：銀行明細新增單筆實際店家（actual_merchant）與據點／門市（actual_branch）欄位。"""
    if not _table_exists(conn, "bank_transactions"):
        return
    cols = _table_columns(conn, "bank_transactions")
    if "actual_merchant" not in cols:
        conn.execute("ALTER TABLE bank_transactions ADD COLUMN actual_merchant TEXT NOT NULL DEFAULT ''")
    if "actual_branch" not in cols:
        conn.execute("ALTER TABLE bank_transactions ADD COLUMN actual_branch TEXT NOT NULL DEFAULT ''")


def _migrate_v5_own_accounts(conn: sqlite3.Connection) -> None:
    """v5：銀行帳號命名表新增本人帳號旗標、來源帳戶與預設交易類別欄位。"""
    if not _table_exists(conn, "bank_counterparty_aliases"):
        return
    cols = _table_columns(conn, "bank_counterparty_aliases")
    if "is_own_account" not in cols:
        conn.execute("ALTER TABLE bank_counterparty_aliases ADD COLUMN is_own_account INTEGER NOT NULL DEFAULT 0")
    if "source_account_id" not in cols:
        conn.execute("ALTER TABLE bank_counterparty_aliases ADD COLUMN source_account_id INTEGER")
    if "default_category" not in cols:
        conn.execute("ALTER TABLE bank_counterparty_aliases ADD COLUMN default_category TEXT NOT NULL DEFAULT ''")


def _migrate_v6_account_unique_by_hash(conn: sqlite3.Connection) -> None:
    """v6：移除 accounts 的 UNIQUE(institution_id, account_type, masked_no)，改以 (institution_id, account_type, currency, account_key_hash) 防撞號。"""
    if not _table_exists(conn, "accounts"):
        return
    prev_fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    if prev_fk:
        conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        cols = (
            "id", "institution_id", "account_type", "currency", "alias",
            "masked_no", "account_key_hash", "last_balance", "last_synced_at",
        )
        _rebuild_table(
            conn,
            "accounts",
            """
            CREATE TABLE accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                institution_id INTEGER NOT NULL,
                account_type TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'TWD',
                alias TEXT NOT NULL,
                masked_no TEXT NOT NULL,
                account_key_hash TEXT,
                last_balance TEXT,
                last_synced_at TEXT,
                FOREIGN KEY (institution_id) REFERENCES institutions(id)
            )
            """,
            cols,
            cols,
        )
        conn.execute("DROP INDEX IF EXISTS idx_accounts_key_hash_unique")
        _create_all_indexes(conn)
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            sample = ", ".join(f"{r[0]}(rowid={r[1]})->{r[2]}" for r in fk_errors[:5])
            raise RuntimeError(f"v6 外鍵完整性驗證失敗（共 {len(fk_errors)} 筆）：{sample}")
    finally:
        if prev_fk:
            conn.execute("PRAGMA foreign_keys = ON;")


MIGRATIONS: tuple[tuple[int, str, MigrationFn], ...] = (
    (1, "legacy columns and sync_log_id", _migrate_v1_legacy_columns),
    (2, "accounts.account_key_hash and query indexes", _migrate_v2_account_key_hash_and_indexes),
    (3, "rebuild tables with sync_log_id FKs, per-account bank dedup_hash unique, drop category_rules", _migrate_v3_rebuild_fks_and_constraints),
    (4, "add actual_merchant and actual_branch to bank_transactions", _migrate_v4_bank_actual_merchant_fields),
    (5, "add own account fields to bank_counterparty_aliases", _migrate_v5_own_accounts),
    (6, "replace accounts masked_no unique with currency+account_key_hash unique", _migrate_v6_account_unique_by_hash),
)


def run_migrations(
    conn: sqlite3.Connection,
    db_path: Path,
    *,
    backup_fn: Callable[..., Path] | None = None,
    is_new_db: bool = False,
) -> int:
    """執行所有尚未套用的資料庫遷移並回傳最終版本號。"""
    current = get_schema_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"資料庫版本 (v{current}) 高於目前程式支援的版本 (v{SCHEMA_VERSION})，"
            "請更新程式碼後再開啟，以避免資料受損。"
        )
    if current == SCHEMA_VERSION:
        return current

    if not is_new_db and backup_fn is not None and db_path.exists() and db_path.stat().st_size > 0:
        backup_fn(db_path, tag=f"before_migrate_v{SCHEMA_VERSION}")

    for version, _desc, migrate_fn in MIGRATIONS:
        if version > current:
            migrate_fn(conn)
            set_schema_version(conn, version)
            current = version

    if current < SCHEMA_VERSION:
        set_schema_version(conn, SCHEMA_VERSION)
        current = SCHEMA_VERSION
    return current
