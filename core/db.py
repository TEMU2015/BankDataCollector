"""本機 SQLite 資料庫層：管理機構、帳戶、電子票證交易、手動編輯稽核歷程、行程連結、分類規則與同步紀錄。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from core.categories import ALL_CATEGORIES, CAT_UNCATEGORIZED, CategoryRule, MERCHANT_RULES
from core.migrations import SCHEMA_VERSION, run_migrations
from core.normalizer import TransactionRecord, classify_transaction
from core.transit import load_youbike_aliases, merge_consecutive_trips, parse_transit_info

PROD_DB_PATH = Path("data") / "bank_collector.db"
TEST_DB_PATH = Path("data") / "bank_collector_test.db"
BACKUPS_DIR = Path("data") / "backups"


def is_test_mode(flag: bool | None = None) -> bool:
    """判斷是否處於全局測試模式（可透過參數或 BDC_TEST_MODE=1 / BDC_ENV=test 啟用）。"""
    if flag is not None:
        return bool(flag)
    env_flag = os.environ.get("BDC_TEST_MODE", "").strip().lower()
    if env_flag in ("1", "true", "yes", "on"):
        return True
    return os.environ.get("BDC_ENV", "").strip().lower() == "test"


def is_test_db_path(db_path: str | Path) -> bool:
    """安全防呆：判斷路徑是否為測試用資料庫（檔名須含 test）。"""
    return "test" in Path(db_path).name.lower()


def get_default_db_path(test_mode: bool | None = None) -> Path:
    """依目前模式回傳預設資料庫路徑。"""
    return TEST_DB_PATH if is_test_mode(test_mode) else PROD_DB_PATH


def enable_test_mode() -> Path:
    """在當前行程啟用全局測試模式並回傳測試資料庫路徑。"""
    os.environ["BDC_TEST_MODE"] = "1"
    return TEST_DB_PATH


def backup_database(
    db_path: str | Path = PROD_DB_PATH,
    backup_dir: str | Path = BACKUPS_DIR,
    *,
    tag: str = "",
) -> Path:
    """使用 SQLite online backup API 安全建立帶時間戳的資料庫備份。"""
    src = Path(db_path)
    if not src.exists():
        raise FileNotFoundError(f"找不到要備份的資料庫：{src}")
    out_dir = Path(backup_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    suffix = f"_{tag.strip()}" if tag.strip() else ""
    dest = out_dir / f"{src.stem}_{stamp}{suffix}{src.suffix}"
    with sqlite3.connect(str(src)) as src_conn, sqlite3.connect(str(dest)) as dst_conn:
        src_conn.backup(dst_conn)
    return dest


def restore_database(
    backup_path: str | Path,
    target_db_path: str | Path = PROD_DB_PATH,
) -> tuple[Path, Path | None]:
    """從備份檔還原資料庫（若目標已存在，會先自動留一份 before_restore 安全備份）。"""
    src = Path(backup_path)
    if not src.exists():
        raise FileNotFoundError(f"找不到備份檔案：{src}")
    dst = Path(target_db_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    safety_backup: Path | None = None
    if dst.exists() and not is_test_db_path(dst):
        safety_backup = backup_database(dst, BACKUPS_DIR, tag="before_restore")
    with sqlite3.connect(str(src)) as src_conn, sqlite3.connect(str(dst)) as dst_conn:
        src_conn.backup(dst_conn)
    return dst, safety_backup


DEFAULT_DB_PATH = get_default_db_path()
ALLOWED_META_FIELDS = (
    "bus_route",
    "boarding_stop",
    "alighting_stop",
    "youbike_return_alias",
    "branch_name",
    "operator_override",
    "user_note",
)


def get_connection(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 15000;")
    return conn


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> Path:
    """初始化資料庫表格與預設分類規則（版本遷移集中於 core.migrations）。"""
    path = Path(db_path)
    is_new_db = (not path.exists()) or path.stat().st_size == 0
    with get_connection(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS institutions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                inst_type TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS accounts (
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
            );

            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                group_name TEXT NOT NULL DEFAULT 'expense'
            );

            CREATE TABLE IF NOT EXISTS e_ticket_cards (
                account_id INTEGER PRIMARY KEY,
                card_brand TEXT NOT NULL,
                is_registered INTEGER NOT NULL DEFAULT 1,
                auto_load_enabled INTEGER NOT NULL DEFAULT 0,
                auto_load_amount TEXT NOT NULL DEFAULT '0',
                FOREIGN KEY (account_id) REFERENCES accounts(id)
            );

            CREATE TABLE IF NOT EXISTS e_ticket_transactions (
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
            );

            CREATE TABLE IF NOT EXISTS transaction_overrides (
                tx_id INTEGER PRIMARY KEY,
                merchant_name TEXT,
                summary TEXT,
                tx_type TEXT,
                category TEXT,
                meta_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (tx_id) REFERENCES e_ticket_transactions(id)
            );

            CREATE TABLE IF NOT EXISTS transaction_edit_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx_id INTEGER NOT NULL,
                field_name TEXT NOT NULL,
                old_value TEXT,
                new_value TEXT,
                edited_at TEXT NOT NULL,
                FOREIGN KEY (tx_id) REFERENCES e_ticket_transactions(id)
            );

            CREATE TABLE IF NOT EXISTS trip_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_tx_id INTEGER NOT NULL,
                exit_tx_id INTEGER NOT NULL,
                link_type TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(entry_tx_id, exit_tx_id),
                FOREIGN KEY (entry_tx_id) REFERENCES e_ticket_transactions(id),
                FOREIGN KEY (exit_tx_id) REFERENCES e_ticket_transactions(id)
            );

            CREATE TABLE IF NOT EXISTS trip_link_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action_type TEXT NOT NULL,
                entry_tx_id INTEGER NOT NULL,
                exit_tx_id INTEGER NOT NULL,
                previous_links_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sync_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER,
                institution_name TEXT NOT NULL,
                status TEXT NOT NULL,
                inserted_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                synced_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES accounts(id)
            );

            CREATE TABLE IF NOT EXISTS builtin_rule_states (
                rule_key TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS custom_category_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL,
                category TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 15,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS account_display_order (
                account_id INTEGER PRIMARY KEY,
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES accounts(id)
            );

            CREATE TABLE IF NOT EXISTS securities_positions (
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
            );

            CREATE TABLE IF NOT EXISTS securities_settlements (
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
            );

            CREATE TABLE IF NOT EXISTS securities_profit_loss (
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
            );

            CREATE TABLE IF NOT EXISTS stock_name_map (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS securities_trades (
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
            );

            CREATE TABLE IF NOT EXISTS bank_transactions (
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
                actual_merchant TEXT NOT NULL DEFAULT '',
                actual_branch TEXT NOT NULL DEFAULT '',
                user_note TEXT NOT NULL DEFAULT '',
                dedup_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                sync_log_id INTEGER,
                UNIQUE(account_id, dedup_hash),
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (sync_log_id) REFERENCES sync_logs(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS bank_counterparty_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bank_code TEXT NOT NULL DEFAULT '',
                account_pattern TEXT NOT NULL,
                alias TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                is_own_account INTEGER NOT NULL DEFAULT 0,
                source_account_id INTEGER,
                default_category TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                UNIQUE(bank_code, account_pattern)
            );

            CREATE TABLE IF NOT EXISTS code_aliases (
                namespace TEXT NOT NULL,
                code TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (namespace, code)
            );
            """
        )

        run_migrations(conn, path, backup_fn=backup_database, is_new_db=is_new_db)

        cat_group_map: dict[str, str] = {}
        try:
            from core.config_store import get_categories_config

            groups = get_categories_config().get("groups") or {}
            if isinstance(groups, dict):
                for g_name, items in groups.items():
                    if isinstance(items, list):
                        for item in items:
                            cat_group_map[str(item).strip()] = str(g_name).strip()
        except Exception:
            pass

        for cat_name in ALL_CATEGORIES:
            conn.execute(
                "INSERT OR IGNORE INTO categories (name, group_name) VALUES (?, ?)",
                (cat_name, cat_group_map.get(cat_name, "expense")),
            )
            if cat_name in cat_group_map:
                conn.execute(
                    "UPDATE categories SET group_name = ? WHERE name = ? AND (group_name IS NULL OR group_name = '' OR group_name = 'expense')",
                    (cat_group_map[cat_name], cat_name),
                )

        # 舊版 category_rules 表已停用（實際改由 builtin_rule_states + custom_category_rules 管理），不再重複寫入。
        _seed_code_aliases_if_needed(conn)
    return path


def compute_account_key_hash(inst_code: str, full_account_no: str, currency: str = "") -> str:
    """計算「機構代碼＋帳號全碼純數字（＋非 TWD 幣別）」的單向 SHA-256 指紋。

    為向下相容既有 TWD 帳戶雜湊，當 currency 為空或 TWD 時維持 `{code}|{digits}`；
    外幣帳戶（如 USD / JPY）則附加 `|{CURRENCY}` 避免同帳號多幣別碰撞。
    """
    code = str(inst_code or "").strip().upper()
    digits = "".join(ch for ch in str(full_account_no or "") if ch.isdigit())
    if not code or not digits:
        return ""
    cur = str(currency or "").strip().upper()
    if cur and cur != "TWD":
        raw_key = f"{code}|{digits}|{cur}"
    else:
        raw_key = f"{code}|{digits}"
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _extract_trailing_digits(masked_no: str) -> str:
    """擷取遮罩帳號尾端連續數字，用於末 4 碼／末 5 碼變更時的同一性比對。"""
    s = str(masked_no or "").strip()
    digits: list[str] = []
    for ch in reversed(s):
        if ch.isdigit():
            digits.append(ch)
        else:
            break
    return "".join(reversed(digits))


def _maybe_upgrade_account_row(
    conn: sqlite3.Connection,
    acc_id: int,
    old_masked: str,
    new_masked: str,
    old_hash: str | None,
    new_hash: str | None,
) -> None:
    """在不覆寫 alias 的前提下，補寫 account_key_hash 並於尾碼變長時原地升級 masked_no。"""
    updates: list[str] = []
    params: list[Any] = []
    old_digits = _extract_trailing_digits(old_masked)
    new_digits = _extract_trailing_digits(new_masked)
    if len(new_digits) > len(old_digits):
        updates.append("masked_no = ?")
        params.append(new_masked)
    clean_new_hash = (new_hash or "").strip()
    if clean_new_hash and not (old_hash or "").strip():
        updates.append("account_key_hash = ?")
        params.append(clean_new_hash)
    if updates:
        params.append(acc_id)
        conn.execute(
            f"UPDATE accounts SET {', '.join(updates)} WHERE id = ?",
            params,
        )


def _find_and_maybe_upgrade_account(
    conn: sqlite3.Connection,
    inst_id: int,
    account_type: str,
    masked_no: str,
    account_key_hash: str | None = None,
) -> int | None:
    """識別帳戶同一性（優先機構＋全碼雜湊，其次遮罩尾碼；不依賴 alias），匹配時保留 alias。"""
    key_hash = (account_key_hash or "").strip()
    if key_hash:
        by_hash = conn.execute(
            """
            SELECT id, masked_no, account_key_hash FROM accounts
            WHERE institution_id = ? AND account_type = ? AND account_key_hash = ?
            """,
            (inst_id, account_type, key_hash),
        ).fetchone()
        if by_hash is not None:
            _maybe_upgrade_account_row(
                conn,
                int(by_hash["id"]),
                str(by_hash["masked_no"] or ""),
                masked_no,
                by_hash["account_key_hash"],
                key_hash,
            )
            return int(by_hash["id"])

    exact = conn.execute(
        """
        SELECT id, masked_no, account_key_hash FROM accounts
        WHERE institution_id = ? AND account_type = ? AND masked_no = ?
        """,
        (inst_id, account_type, masked_no),
    ).fetchone()
    if exact is not None:
        existing_hash = str(exact["account_key_hash"] or "").strip()
        if key_hash and existing_hash and existing_hash != key_hash:
            # 同一遮罩字串但全碼雜湊不同，代表是兩個不同帳號，不可誤合併
            return None
        _maybe_upgrade_account_row(
            conn,
            int(exact["id"]),
            str(exact["masked_no"] or ""),
            masked_no,
            existing_hash or None,
            key_hash or None,
        )
        return int(exact["id"])

    new_digits = _extract_trailing_digits(masked_no)
    if len(new_digits) < 4:
        return None

    candidates = conn.execute(
        """
        SELECT id, masked_no, account_key_hash FROM accounts
        WHERE institution_id = ? AND account_type = ?
        """,
        (inst_id, account_type),
    ).fetchall()
    matched: list[sqlite3.Row] = []
    for row in candidates:
        existing_hash = str(row["account_key_hash"] or "").strip()
        if key_hash and existing_hash and existing_hash != key_hash:
            continue
        old_digits = _extract_trailing_digits(str(row["masked_no"] or ""))
        if len(old_digits) < 4:
            continue
        if old_digits.endswith(new_digits) or new_digits.endswith(old_digits):
            matched.append(row)

    if len(matched) != 1:
        return None

    row = matched[0]
    _maybe_upgrade_account_row(
        conn,
        int(row["id"]),
        str(row["masked_no"] or ""),
        masked_no,
        row["account_key_hash"],
        key_hash or None,
    )
    return int(row["id"])


def ensure_e_ticket_account(
    conn: sqlite3.Connection,
    inst_code: str,
    inst_name: str,
    card_brand: str,
    masked_no: str,
    alias: str | None = None,
    account_key_hash: str | None = None,
) -> int:
    """確保電子票證機構與指定遮罩卡號帳戶存在，回傳 account_id。"""
    conn.execute(
        """
        INSERT OR IGNORE INTO institutions (code, name, inst_type)
        VALUES (?, ?, 'e_ticket')
        """,
        (inst_code, inst_name),
    )
    inst_row = conn.execute(
        "SELECT id FROM institutions WHERE code = ?",
        (inst_code,),
    ).fetchone()
    inst_id = int(inst_row["id"])

    account_id = _find_and_maybe_upgrade_account(
        conn,
        inst_id,
        "e_ticket",
        masked_no,
        account_key_hash=account_key_hash,
    )
    if account_id is None:
        display_alias = alias.strip() if alias and alias.strip() else f"{card_brand} ({masked_no})"
        key_hash = (account_key_hash or "").strip() or None
        conn.execute(
            """
            INSERT OR IGNORE INTO accounts (institution_id, account_type, currency, alias, masked_no, account_key_hash)
            VALUES (?, 'e_ticket', 'TWD', ?, ?, ?)
            """,
            (inst_id, display_alias, masked_no, key_hash),
        )
        acc_row = conn.execute(
            """
            SELECT id FROM accounts
            WHERE institution_id = ? AND account_type = 'e_ticket' AND masked_no = ?
            """,
            (inst_id, masked_no),
        ).fetchone()
        account_id = int(acc_row["id"])

    conn.execute(
        """
        INSERT OR IGNORE INTO e_ticket_cards (account_id, card_brand)
        VALUES (?, ?)
        """,
        (account_id, card_brand),
    )
    return account_id


def ensure_icash_account(conn: sqlite3.Connection, masked_no: str, alias: str | None = None) -> int:
    """確保愛金卡機構與指定遮罩卡號帳戶存在，回傳 account_id。"""
    return ensure_e_ticket_account(
        conn,
        inst_code="ICASH",
        inst_name="icash 2.0",
        card_brand="icash 2.0",
        masked_no=masked_no,
        alias=alias,
    )


def ensure_ipass_account(conn: sqlite3.Connection, masked_no: str, alias: str | None = None) -> int:
    """確保一卡通機構與指定遮罩卡號帳戶存在，回傳 account_id。"""
    return ensure_e_ticket_account(
        conn,
        inst_code="IPASS",
        inst_name="iPASS 一卡通",
        card_brand="iPASS 一卡通",
        masked_no=masked_no,
        alias=alias,
    )


def ensure_easycard_account(conn: sqlite3.Connection, masked_no: str, alias: str | None = None) -> int:
    """確保悠遊卡機構與指定遮罩卡號帳戶存在，回傳 account_id。"""
    return ensure_e_ticket_account(
        conn,
        inst_code="EASYCARD",
        inst_name="EasyCard 悠遊卡",
        card_brand="EasyCard 悠遊卡",
        masked_no=masked_no,
        alias=alias,
    )


def insert_e_ticket_transactions(
    conn: sqlite3.Connection,
    account_id: int,
    records: list[TransactionRecord],
    latest_balance: Decimal | None = None,
    sync_log_id: int | None = None,
) -> tuple[int, int]:
    """以 dedup_hash 去重寫入電子票證交易明細，回傳 (新增筆數, 略過筆數)。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    inserted = 0
    skipped = 0
    effective_rules = _load_effective_rules_from_conn(conn)

    for record in records:
        eff_cat, eff_internal = classify_transaction(
            f"{record.merchant_name} {record.location} {record.raw_description}",
            record.amount,
            tx_type=record.tx_type,
            rules=effective_rules,
            transfer_evidence=bool(record.is_internal_transfer),
        )
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO e_ticket_transactions (
                account_id, tx_datetime, tx_type, amount, balance_after,
                raw_description, merchant_name, location, category,
                is_internal_transfer, extra_json, dedup_hash, created_at, sync_log_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                record.tx_datetime,
                record.tx_type,
                str(record.amount),
                None if record.balance_after is None else str(record.balance_after),
                record.raw_description,
                record.merchant_name,
                record.location,
                eff_cat,
                int(eff_internal),
                json.dumps(record.extra, ensure_ascii=False),
                record.dedup_hash,
                now_iso,
                sync_log_id,
            ),
        )
        if cursor.rowcount == 1:
            inserted += 1
        else:
            skipped += 1

    if latest_balance is None and records:
        for rec in records:
            if rec.balance_after is not None:
                latest_balance = rec.balance_after
                break

    if latest_balance is not None:
        conn.execute(
            "UPDATE accounts SET last_balance = ?, last_synced_at = ? WHERE id = ?",
            (str(latest_balance), now_iso, account_id),
        )
    else:
        conn.execute(
            "UPDATE accounts SET last_synced_at = ? WHERE id = ?",
            (now_iso, account_id),
        )

    return inserted, skipped


def log_sync(
    conn: sqlite3.Connection,
    account_id: int | None,
    institution_name: str,
    status: str,
    inserted_count: int = 0,
    skipped_count: int = 0,
    message: str = "",
) -> int:
    """寫入單次同步狀態紀錄，並回傳 sync_logs.id。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    cur = conn.execute(
        """
        INSERT INTO sync_logs (
            account_id, institution_name, status, inserted_count, skipped_count, message, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (account_id, institution_name, status, inserted_count, skipped_count, message, now_iso),
    )
    return int(cur.lastrowid)


def update_sync_log(
    conn: sqlite3.Connection,
    sync_log_id: int,
    *,
    status: str,
    inserted_count: int = 0,
    skipped_count: int = 0,
    message: str = "",
) -> None:
    """更新單次同步狀態與統計筆數。"""
    conn.execute(
        """
        UPDATE sync_logs
        SET status = ?, inserted_count = ?, skipped_count = ?, message = ?
        WHERE id = ?
        """,
        (status, inserted_count, skipped_count, message, int(sync_log_id)),
    )


def link_trip(db_path: str | Path, entry_tx_id: int, exit_tx_id: int) -> dict[str, Any]:
    """手動將兩筆交易連結為同一趟行程（並保存前次狀態供復原）。"""
    init_db(db_path)
    eid, xid = int(entry_tx_id), int(exit_tx_id)
    if eid == xid:
        raise ValueError("不能將同一筆交易與自己連結。")
    now_iso = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        for tid in (eid, xid):
            row = conn.execute("SELECT id FROM e_ticket_transactions WHERE id = ?", (tid,)).fetchone()
            if row is None:
                raise ValueError(f"找不到交易紀錄 ID：{tid}")
        prev_rows = [
            {
                "entry_tx_id": int(r["entry_tx_id"]),
                "exit_tx_id": int(r["exit_tx_id"]),
                "link_type": r["link_type"],
                "created_at": r["created_at"],
            }
            for r in conn.execute(
                """
                SELECT entry_tx_id, exit_tx_id, link_type, created_at
                FROM trip_links
                WHERE (entry_tx_id IN (?, ?) OR exit_tx_id IN (?, ?))
                """,
                (eid, xid, eid, xid),
            ).fetchall()
        ]
        conn.execute(
            """
            INSERT INTO trip_link_history (action_type, entry_tx_id, exit_tx_id, previous_links_json, created_at)
            VALUES ('manual_link', ?, ?, ?, ?)
            """,
            (eid, xid, json.dumps(prev_rows, ensure_ascii=False), now_iso),
        )
        # 移除此兩筆既有連結或封鎖紀錄，確保每筆最多屬於一組手動連結
        conn.execute(
            """
            DELETE FROM trip_links
            WHERE (entry_tx_id IN (?, ?) OR exit_tx_id IN (?, ?))
            """,
            (eid, xid, eid, xid),
        )
        conn.execute(
            """
            INSERT INTO trip_links (entry_tx_id, exit_tx_id, link_type, created_at)
            VALUES (?, ?, 'manual_link', ?)
            """,
            (eid, xid, now_iso),
        )
    return {"entry_tx_id": eid, "exit_tx_id": xid, "link_type": "manual_link"}


def unlink_trip(db_path: str | Path, entry_tx_id: int, exit_tx_id: int) -> dict[str, Any]:
    """解除指定行程（移除手動連結並加入封鎖，避免自動重新合併；並保存前次狀態供復原）。"""
    init_db(db_path)
    eid, xid = int(entry_tx_id), int(exit_tx_id)
    now_iso = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        prev_rows = [
            {
                "entry_tx_id": int(r["entry_tx_id"]),
                "exit_tx_id": int(r["exit_tx_id"]),
                "link_type": r["link_type"],
                "created_at": r["created_at"],
            }
            for r in conn.execute(
                """
                SELECT entry_tx_id, exit_tx_id, link_type, created_at
                FROM trip_links
                WHERE (entry_tx_id = ? AND exit_tx_id = ?)
                   OR (entry_tx_id = ? AND exit_tx_id = ?)
                """,
                (eid, xid, xid, eid),
            ).fetchall()
        ]
        conn.execute(
            """
            INSERT INTO trip_link_history (action_type, entry_tx_id, exit_tx_id, previous_links_json, created_at)
            VALUES ('unlink_block', ?, ?, ?, ?)
            """,
            (eid, xid, json.dumps(prev_rows, ensure_ascii=False), now_iso),
        )
        conn.execute(
            """
            DELETE FROM trip_links
            WHERE (entry_tx_id = ? AND exit_tx_id = ?)
               OR (entry_tx_id = ? AND exit_tx_id = ?)
            """,
            (eid, xid, xid, eid),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO trip_links (entry_tx_id, exit_tx_id, link_type, created_at)
            VALUES (?, ?, 'unlink_block', ?)
            """,
            (eid, xid, now_iso),
        )
    return {"entry_tx_id": eid, "exit_tx_id": xid, "link_type": "unlink_block"}


def undo_last_trip_link(db_path: str | Path) -> dict[str, Any]:
    """復原最近一次行程連結或解除操作。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        hist = conn.execute(
            """
            SELECT id, action_type, entry_tx_id, exit_tx_id, previous_links_json, created_at
            FROM trip_link_history
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        if hist is None:
            raise ValueError("目前沒有可復原的行程連結變更。")

        eid = int(hist["entry_tx_id"])
        xid = int(hist["exit_tx_id"])
        action_type = str(hist["action_type"])

        try:
            prev_rows = json.loads(hist["previous_links_json"] or "[]")
            if not isinstance(prev_rows, list):
                prev_rows = []
        except json.JSONDecodeError:
            prev_rows = []

        if action_type == "manual_link":
            conn.execute(
                """
                DELETE FROM trip_links
                WHERE (entry_tx_id IN (?, ?) OR exit_tx_id IN (?, ?))
                """,
                (eid, xid, eid, xid),
            )
        else:
            conn.execute(
                """
                DELETE FROM trip_links
                WHERE (entry_tx_id = ? AND exit_tx_id = ?)
                   OR (entry_tx_id = ? AND exit_tx_id = ?)
                """,
                (eid, xid, xid, eid),
            )

        for prev in prev_rows:
            conn.execute(
                """
                INSERT OR REPLACE INTO trip_links (entry_tx_id, exit_tx_id, link_type, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    int(prev["entry_tx_id"]),
                    int(prev["exit_tx_id"]),
                    str(prev["link_type"]),
                    str(prev.get("created_at") or datetime.now().isoformat(timespec="seconds")),
                ),
            )

        conn.execute("DELETE FROM trip_link_history WHERE id = ?", (int(hist["id"]),))

    return {
        "undone": True,
        "action_type": action_type,
        "entry_tx_id": eid,
        "exit_tx_id": xid,
        "restored_count": len(prev_rows),
    }


def update_transaction_override(
    db_path: str | Path,
    tx_id: int,
    merchant_name: str | None = None,
    tx_type: str | None = None,
    category: str | None = None,
    structured_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """儲存結構化手動編輯（嚴禁修改金額、餘額與原始摘要）。

    原始同步資料永久保留於 `e_ticket_transactions` 絕不覆寫，
    每次變更都會追加寫入 `transaction_edit_history` 作為稽核歷程。
    """
    init_db(db_path)
    now_iso = datetime.now().isoformat(timespec="seconds")
    allowed_fields = {
        "merchant_name": merchant_name,
        "tx_type": tx_type,
        "category": category,
    }

    with get_connection(db_path) as conn:
        raw_row = conn.execute(
            "SELECT * FROM e_ticket_transactions WHERE id = ?",
            (int(tx_id),),
        ).fetchone()
        if raw_row is None:
            raise ValueError(f"找不到交易紀錄 ID：{tx_id}")

        ov_row = conn.execute(
            "SELECT * FROM transaction_overrides WHERE tx_id = ?",
            (int(tx_id),),
        ).fetchone()

        old_meta: dict[str, str] = {}
        if ov_row and ov_row["meta_json"]:
            try:
                parsed = json.loads(ov_row["meta_json"])
                if isinstance(parsed, dict):
                    old_meta = {str(k): str(v) for k, v in parsed.items() if v is not None}
            except json.JSONDecodeError:
                old_meta = {}

        current_vals = {
            "merchant_name": (
                ov_row["merchant_name"]
                if ov_row and ov_row["merchant_name"] is not None
                else raw_row["merchant_name"]
            ),
            "tx_type": (
                ov_row["tx_type"]
                if ov_row and ov_row["tx_type"] is not None
                else raw_row["tx_type"]
            ),
            "category": (
                ov_row["category"]
                if ov_row and ov_row["category"] is not None
                else raw_row["category"]
            ),
        }

        new_ov: dict[str, str | None] = {
            "merchant_name": ov_row["merchant_name"] if ov_row else None,
            "summary": ov_row["summary"] if ov_row else None,
            "tx_type": ov_row["tx_type"] if ov_row else None,
            "category": ov_row["category"] if ov_row else None,
        }
        changed: list[tuple[str, str, str]] = []
        for field, val in allowed_fields.items():
            if val is None:
                continue
            cleaned = str(val).strip()
            if cleaned == "":
                if current_vals[field] != raw_row[field]:
                    changed.append((field, str(current_vals[field] or ""), str(raw_row[field] or "")))
                new_ov[field] = None
                continue
            if cleaned != str(current_vals[field] or ""):
                changed.append((field, str(current_vals[field] or ""), cleaned))
            new_ov[field] = cleaned

        new_meta = dict(old_meta)
        if isinstance(structured_meta, dict):
            for key in ALLOWED_META_FIELDS:
                if key not in structured_meta:
                    continue
                cleaned = str(structured_meta.get(key) or "").strip()
                old_val = old_meta.get(key, "")
                if cleaned == "":
                    if key in new_meta:
                        changed.append((key, old_val, ""))
                        del new_meta[key]
                else:
                    if cleaned != old_val:
                        changed.append((key, old_val, cleaned))
                    new_meta[key] = cleaned

        meta_json = json.dumps(new_meta, ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO transaction_overrides (
                tx_id, merchant_name, summary, tx_type, category, meta_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tx_id) DO UPDATE SET
                merchant_name = excluded.merchant_name,
                summary = excluded.summary,
                tx_type = excluded.tx_type,
                category = excluded.category,
                meta_json = excluded.meta_json,
                updated_at = excluded.updated_at
            """,
            (
                int(tx_id),
                new_ov["merchant_name"],
                new_ov["summary"],
                new_ov["tx_type"],
                new_ov["category"],
                meta_json,
                now_iso,
            ),
        )

        for field, old_val, new_val in changed:
            conn.execute(
                """
                INSERT INTO transaction_edit_history (tx_id, field_name, old_value, new_value, edited_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(tx_id), field, old_val, new_val, now_iso),
            )

    youbike_alias_applied: dict[str, str] | None = None
    if isinstance(structured_meta, dict) and "youbike_return_alias" in structured_meta:
        try:
            with get_connection(db_path) as conn:
                raw_info = conn.execute(
                    "SELECT tx_type, merchant_name, location, extra_json FROM e_ticket_transactions WHERE id = ?",
                    (int(tx_id),),
                ).fetchone()
            if raw_info:
                try:
                    extra = json.loads(raw_info["extra_json"] or "{}")
                    if not isinstance(extra, dict):
                        extra = {}
                except json.JSONDecodeError:
                    extra = {}
                tinfo = parse_transit_info(
                    str(raw_info["location"] or raw_info["merchant_name"] or ""),
                    str(raw_info["tx_type"] or ""),
                    str(extra.get("domain_name") or ""),
                    youbike_aliases={},
                )
                cleaned_alias = str(structured_meta.get("youbike_return_alias") or "").strip()
                if tinfo.station_code and cleaned_alias:
                    save_code_map_json(db_path)
                    youbike_alias_applied = {
                        "station_code": tinfo.station_code.upper(),
                        "alias": cleaned_alias,
                    }
        except Exception:
            youbike_alias_applied = None

    return {
        "tx_id": int(tx_id),
        "changed_count": len(changed),
        "updated_at": now_iso,
        "youbike_alias_applied": youbike_alias_applied,
    }


def _extract_account_label(alias: str, institution_name: str, masked_no: str) -> str:
    text = (alias or "").strip()
    inst = (institution_name or "").strip()
    if inst and text.startswith(inst):
        text = text[len(inst):].strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    return text or masked_no or "default"


def _classify_account_group(account_type: str, institution_name: str) -> str:
    t = (account_type or "").strip().lower()
    name = (institution_name or "").strip()
    if t == "e_ticket" or any(k in name for k in ("悠遊卡", "一卡通", "icash", "愛金卡", "EasyCard", "iPASS")):
        return "電子票證"
    if t == "brokerage" or t == "securities" or any(k in name for k in ("證券", "期貨", "投信", "投顧")):
        return "證券"
    return "銀行"


def update_account_order(db_path: str | Path, ordered_ids: list[int]) -> dict[str, Any]:
    """儲存帳戶在帳戶頁面中的自訂排序。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    init_db(db_path)
    with get_connection(db_path) as conn:
        for idx, acc_id in enumerate(ordered_ids):
            conn.execute(
                """
                INSERT INTO account_display_order (account_id, sort_order, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    sort_order = excluded.sort_order,
                    updated_at = excluded.updated_at
                """,
                (int(acc_id), int(idx), now_iso),
            )
    return {"updated_count": len(ordered_ids), "updated_at": now_iso}


def get_dashboard_data(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, Any]:
    """讀取儀表板所需彙總資料（保留原始紀錄並附加結構化編輯、行程連結與解除規則）。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        accounts = [
            dict(row)
            for row in conn.execute(
                """
                SELECT a.*, i.code AS institution_code, i.name AS institution_name
                FROM accounts a
                JOIN institutions i ON a.institution_id = i.id
                ORDER BY a.id ASC
                """
            ).fetchall()
        ]
        raw_rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT
                    t.*,
                    a.alias AS account_alias,
                    a.masked_no AS account_masked_no,
                    i.name AS institution_name,
                    ov.merchant_name AS override_merchant_name,
                    ov.summary AS override_summary,
                    ov.tx_type AS override_tx_type,
                    ov.category AS override_category,
                    ov.meta_json AS override_meta_json,
                    ov.updated_at AS override_updated_at
                FROM e_ticket_transactions t
                JOIN accounts a ON t.account_id = a.id
                JOIN institutions i ON a.institution_id = i.id
                LEFT JOIN transaction_overrides ov ON ov.tx_id = t.id
                ORDER BY t.tx_datetime DESC, t.id DESC
                LIMIT 1000
                """
            ).fetchall()
        ]
        history_rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT tx_id, field_name, old_value, new_value, edited_at
                FROM transaction_edit_history
                ORDER BY edited_at DESC, id DESC
                """
            ).fetchall()
        ]
        link_rows = [
            dict(row)
            for row in conn.execute(
                "SELECT entry_tx_id, exit_tx_id, link_type FROM trip_links"
            ).fetchall()
        ]
        trip_hist_count = int(
            conn.execute("SELECT COUNT(*) AS cnt FROM trip_link_history").fetchone()["cnt"]
        )
        last_hist_row = conn.execute(
            """
            SELECT action_type, entry_tx_id, exit_tx_id, created_at
            FROM trip_link_history
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        sync_logs = [
            dict(row)
            for row in conn.execute(
                """
                SELECT * FROM sync_logs
                ORDER BY synced_at DESC, id DESC
                LIMIT 20
                """
            ).fetchall()
        ]

    history_by_tx: dict[int, list[dict[str, Any]]] = {}
    for h in history_rows:
        history_by_tx.setdefault(int(h["tx_id"]), []).append(h)

    manual_links: list[tuple[int, int]] = []
    unlinked_pairs: set[tuple[int, int]] = set()
    for lr in link_rows:
        pair = (int(lr["entry_tx_id"]), int(lr["exit_tx_id"]))
        if lr["link_type"] == "manual_link":
            manual_links.append(pair)
        elif lr["link_type"] == "unlink_block":
            unlinked_pairs.add(pair)

    from core.code_resolver import resolve_merchant_code

    code_aliases_map = get_code_aliases_map(db_path)
    youbike_aliases = {
        k: v
        for k, v in (code_aliases_map.get("YOUBIKE") or {}).items()
        if v
    }
    for k, v in list(youbike_aliases.items()):
        youbike_aliases[k.upper()] = v
    transactions: list[dict[str, Any]] = []
    for row in raw_rows:
        try:
            extra = json.loads(row.get("extra_json") or "{}")
            if not isinstance(extra, dict):
                extra = {}
        except json.JSONDecodeError:
            extra = {}

        ov_meta: dict[str, str] = {}
        if row.get("override_meta_json"):
            try:
                parsed_meta = json.loads(row["override_meta_json"])
                if isinstance(parsed_meta, dict):
                    ov_meta = {str(k): str(v) for k, v in parsed_meta.items() if v is not None}
            except json.JSONDecodeError:
                ov_meta = {}

        domain_name = str(extra.get("domain_name") or "")
        provider_name = str(extra.get("provider") or "")
        place_candidate = (
            provider_name
            if "-" in provider_name
            else str(row.get("location") or row.get("merchant_name") or "")
        )
        tinfo = parse_transit_info(
            place_candidate,
            str(row.get("tx_type") or ""),
            domain_name or provider_name,
            youbike_aliases=youbike_aliases,
        )
        raw_op = tinfo.operator or str(extra.get("transit_operator") or "")
        raw_route = tinfo.route_station or str(extra.get("transit_route_station") or "")
        is_transit = tinfo.is_transit or bool(extra.get("transit_operator"))

        operator_display = ov_meta.get("operator_override") or raw_op
        is_bus_op = any(k in raw_op for k in ("客運", "公車", "巨業交通"))
        bus_route = (
            ov_meta.get("bus_route")
            or str(extra.get("bus_route") or "")
            or (raw_route if is_bus_op and "-" in provider_name else "")
        )
        boarding_stop = ov_meta.get("boarding_stop", "")
        alighting_stop = ov_meta.get("alighting_stop", "")
        yb_return_alias = ov_meta.get("youbike_return_alias", "")
        branch_name = ov_meta.get("branch_name", "")
        user_note = ov_meta.get("user_note", "")

        route_display = raw_route
        if yb_return_alias and tinfo.station_code:
            route_display = f"{tinfo.vehicle_type} · {yb_return_alias} ({tinfo.station_code})"
        elif boarding_stop and alighting_stop:
            route_display = f"{boarding_stop} → {alighting_stop}"
        elif boarding_stop and not tinfo.station_code:
            route_display = boarding_stop
        elif alighting_stop:
            route_display = alighting_stop
        elif branch_name:
            route_display = branch_name

        tx_id = int(row["id"])
        synced_at = str(row.get("created_at") or "")
        raw_seq = str(extra.get("seq") or "").strip()
        dedup_hash = str(row.get("dedup_hash") or "")
        raw_snapshot = {
            "id": tx_id,
            "seq": raw_seq,
            "dedup_hash": dedup_hash,
            "synced_at": synced_at,
            "tx_datetime": row["tx_datetime"],
            "tx_type": row["tx_type"],
            "merchant_name": row["merchant_name"],
            "raw_description": row["raw_description"],
            "location": row["location"],
            "category": row["category"],
            "amount": row["amount"],
            "balance_after": row["balance_after"],
            "domain_name": domain_name,
            "provider": provider_name,
            "transit_operator": raw_op,
            "transit_route_station": raw_route,
            "bus_route": bus_route,
            "created_at": synced_at,
        }

        ov_merchant = row.get("override_merchant_name")
        ov_tx_type = row.get("override_tx_type")
        ov_category = row.get("override_category")

        item = dict(row)
        item["account_label"] = _extract_account_label(
            row.get("account_alias") or "",
            row.get("institution_name") or "",
            row.get("account_masked_no") or "",
        )
        item["synced_at"] = synced_at
        item["seq"] = raw_seq
        item["dedup_hash"] = dedup_hash
        item["provider"] = provider_name
        raw_merchant = str(row["merchant_name"] or "")
        resolved_merchant = raw_merchant
        if ov_merchant is None:
            candidate_text = raw_merchant or str(row.get("raw_description") or "")
            rm_name, rm_tag = resolve_merchant_code(candidate_text, code_tables=code_aliases_map)
            if rm_tag and rm_name and rm_name != candidate_text:
                resolved_merchant = rm_name
        item["raw_tx_type"] = row["tx_type"]
        item["effective_tx_type"] = ov_tx_type if ov_tx_type is not None else row["tx_type"]
        item["effective_merchant"] = ov_merchant if ov_merchant is not None else resolved_merchant
        item["category"] = ov_category if ov_category is not None else row["category"]
        item["is_transit"] = is_transit
        item["raw_operator"] = raw_op
        item["raw_route_station"] = raw_route
        item["transit_operator"] = operator_display
        item["transit_route_station"] = route_display
        item["bus_route"] = bus_route
        item["boarding_stop"] = boarding_stop
        item["alighting_stop"] = alighting_stop
        item["youbike_return_alias"] = yb_return_alias
        item["branch_name"] = branch_name
        item["user_note"] = user_note
        item["youbike_region"] = tinfo.region
        item["youbike_vehicle_type"] = tinfo.vehicle_type
        item["youbike_station_code"] = tinfo.station_code
        item["youbike_station_alias"] = tinfo.station_alias
        item["domain_name"] = domain_name
        item["is_edited"] = any(v is not None for v in (ov_merchant, ov_tx_type, ov_category)) or bool(ov_meta)
        item["is_merged_trip"] = False
        item["is_manual_link"] = False
        item["merged_raw_ids"] = [tx_id]
        item["trip_info"] = None
        item["raw_snapshots"] = [raw_snapshot]
        item["edit_history"] = history_by_tx.get(tx_id, [])
        transactions.append(item)

    merged_transactions = merge_consecutive_trips(
        transactions,
        manual_links=manual_links,
        unlinked_pairs=unlinked_pairs,
    )

    tx_stats_by_account: dict[int, dict[str, Any]] = {}
    for tx in transactions:
        acc_id = int(tx["account_id"])
        st = tx_stats_by_account.setdefault(
            acc_id,
            {"tx_count": 0, "last_tx_at": "", "expense_total": Decimal("0"), "topup_total": Decimal("0")},
        )
        st["tx_count"] += 1
        dt = str(tx.get("tx_datetime") or "")
        if dt > st["last_tx_at"]:
            st["last_tx_at"] = dt
        amt = Decimal(str(tx["amount"]))
        if bool(tx["is_internal_transfer"]) or (amt > 0 and "加值" in str(tx["raw_tx_type"])):
            if amt > 0:
                st["topup_total"] += amt
        elif amt < 0:
            st["expense_total"] += abs(amt)

    for acc in accounts:
        st = tx_stats_by_account.get(int(acc["id"]), {})
        acc["account_label"] = _extract_account_label(
            acc.get("alias") or "",
            acc.get("institution_name") or "",
            acc.get("masked_no") or "",
        )
        acc["tx_count"] = int(st.get("tx_count", 0))
        acc["last_tx_at"] = str(st.get("last_tx_at", ""))
        acc["expense_total"] = str(st.get("expense_total", Decimal("0")))
        acc["topup_total"] = str(st.get("topup_total", Decimal("0")))
        acc["institution_group"] = _classify_account_group(
            str(acc.get("account_type") or ""),
            str(acc.get("institution_name") or ""),
        )
        acc["card_display_name"] = _extract_account_label(
            str(acc.get("alias") or ""),
            str(acc.get("institution_name") or ""),
            str(acc.get("masked_no") or ""),
        )
        acc["display_masked_no"] = str(acc.get("masked_no") or "")

    with get_connection(db_path) as conn:
        order_rows = conn.execute(
            "SELECT account_id, sort_order FROM account_display_order"
        ).fetchall()
    order_map = {int(r["account_id"]): int(r["sort_order"]) for r in order_rows}
    group_rank = {"銀行": 0, "證券": 1, "電子票證": 2}
    for acc in accounts:
        acc["display_order"] = order_map.get(int(acc["id"]), 100000 + int(acc["id"]))
    accounts.sort(
        key=lambda a: (
            group_rank.get(a["institution_group"], 9),
            str(a.get("institution_name") or ""),
            int(a["display_order"]),
            int(a["id"]),
        )
    )

    total_balance = Decimal("0")
    for acc in accounts:
        if acc.get("last_balance") is not None:
            total_balance += Decimal(str(acc["last_balance"]))

    total_expense = Decimal("0")
    total_topup = Decimal("0")
    category_totals: dict[str, Decimal] = {}
    uncategorized_merchants: list[str] = []

    for tx in transactions:
        amt = Decimal(str(tx["amount"]))
        is_internal = bool(tx["is_internal_transfer"])
        cat = tx["category"]
        if is_internal or (amt > 0 and "加值" in tx["raw_tx_type"]):
            if amt > 0:
                total_topup += amt
        elif amt < 0:
            expense = abs(amt)
            total_expense += expense
            category_totals[cat] = category_totals.get(cat, Decimal("0")) + expense
        merchant_name = tx["effective_merchant"]
        if cat == CAT_UNCATEGORIZED and merchant_name:
            if merchant_name not in uncategorized_merchants:
                uncategorized_merchants.append(merchant_name)

    last_synced_at = sync_logs[0]["synced_at"] if sync_logs else "尚未同步"

    rules_data = get_category_rules_data(db_path)

    return {
        "last_synced_at": last_synced_at,
        "total_balance": str(total_balance),
        "total_expense": str(total_expense),
        "total_topup": str(total_topup),
        "tx_count": len(merged_transactions),
        "raw_tx_count": len(transactions),
        "uncategorized_count": len(uncategorized_merchants),
        "uncategorized_merchants": uncategorized_merchants[:8],
        "category_totals": [
            {"category": k, "amount": float(v)}
            for k, v in sorted(category_totals.items(), key=lambda x: x[1], reverse=True)
        ],
        "all_categories": list(ALL_CATEGORIES),
        "builtin_rules": rules_data["builtin_rules"],
        "custom_rules": rules_data["custom_rules"],
        "can_undo_trip_link": trip_hist_count > 0,
        "last_trip_action": dict(last_hist_row) if last_hist_row else None,
        "accounts": accounts,
        "sync_logs": sync_logs,
        "transactions": transactions,
        "merged_transactions": merged_transactions,
        "securities": get_securities_data(db_path),
        "bank": get_bank_data(db_path),
        "banks_config": _safe_get_banks_config(),
        "e_payments_config": _safe_get_e_payments_config(),
        "category_groups": _safe_get_category_groups(db_path),
        "code_map": code_aliases_map,
    }


def _seed_code_aliases_if_needed(conn: sqlite3.Connection) -> None:
    """將唯讀 config/code_map.json 與舊版 data/*.json 一次性匯入 SQLite code_aliases（不覆蓋已存在非空項目）。"""
    now = datetime.now().isoformat(timespec="seconds")
    root = Path(__file__).resolve().parent.parent
    seed_sources: list[tuple[str, dict[str, str]]] = []

    def _load_json_dict(p: Path) -> dict[str, Any]:
        if not p.exists():
            return {}
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    # 優先序：data/youbike_aliases.json > data/code_map.json > config/code_map.json
    yb_legacy = _load_json_dict(root / "data" / "youbike_aliases.json")
    if yb_legacy:
        seed_sources.append(
            ("YOUBIKE", {str(k).upper().strip(): str(v).strip() for k, v in yb_legacy.items() if str(k).strip()})
        )

    for path in (root / "data" / "code_map.json", root / "config" / "code_map.json"):
        raw_map = _load_json_dict(path)
        for ns, mapping in raw_map.items():
            if isinstance(mapping, dict):
                ns_key = str(ns).upper().strip()
                seed_sources.append(
                    (ns_key, {str(k).upper().strip(): str(v).strip() for k, v in mapping.items() if str(k).strip()})
                )

    for ns_key, entries in seed_sources:
        for code_key, label_val in entries.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO code_aliases (namespace, code, label, note, updated_at)
                VALUES (?, ?, ?, '', ?)
                """,
                (ns_key, code_key, label_val, now),
            )
            if label_val:
                conn.execute(
                    """
                    UPDATE code_aliases
                    SET label = ?, updated_at = ?
                    WHERE namespace = ? AND code = ? AND (label IS NULL OR TRIM(label) = '')
                    """,
                    (label_val, now, ns_key, code_key),
                )


def get_code_aliases_map(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, dict[str, str]]:
    """自 SQLite `code_aliases` 讀取所有代碼對照表。"""
    with get_connection(db_path) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'code_aliases'"
        ).fetchone()
        if not has_tbl:
            return {}
        rows = conn.execute(
            "SELECT namespace, code, label FROM code_aliases ORDER BY namespace ASC, code ASC"
        ).fetchall()
    result: dict[str, dict[str, str]] = {}
    for row in rows:
        ns = str(row["namespace"]).upper().strip()
        code = str(row["code"]).upper().strip()
        label = str(row["label"] or "").strip()
        if ns and code:
            result.setdefault(ns, {})[code] = label
    return result


def upsert_code_alias(
    db_path: str | Path,
    namespace: str,
    code: str,
    label: str,
    note: str = "",
) -> dict[str, dict[str, str]]:
    """新增或更新單筆代碼對照至 SQLite `code_aliases`。"""
    ns_key = str(namespace).upper().strip()
    code_key = str(code).upper().strip()
    if not ns_key or not code_key:
        raise ValueError("代碼類型與代碼皆不可為空。")
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO code_aliases (namespace, code, label, note, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(namespace, code) DO UPDATE SET
                label = excluded.label,
                note = CASE WHEN excluded.note != '' THEN excluded.note ELSE code_aliases.note END,
                updated_at = excluded.updated_at
            """,
            (ns_key, code_key, str(label).strip(), str(note or "").strip(), now),
        )
    return get_code_aliases_map(db_path)


def delete_code_alias(
    db_path: str | Path,
    namespace: str,
    code: str,
) -> dict[str, dict[str, str]]:
    """從 SQLite `code_aliases` 刪除單筆代碼對照。"""
    ns_key = str(namespace).upper().strip()
    code_key = str(code).upper().strip()
    if not ns_key or not code_key:
        raise ValueError("代碼類型與代碼皆不可為空。")
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            "DELETE FROM code_aliases WHERE namespace = ? AND code = ?",
            (ns_key, code_key),
        )
    return get_code_aliases_map(db_path)


def get_category_groups_from_db(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, list[str]]:
    """自 SQLite `categories` 讀取分類群組（expense／income／transfer）。"""
    with get_connection(db_path) as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(categories)").fetchall()}
        if "group_name" not in cols:
            return {}
        rows = conn.execute("SELECT name, group_name FROM categories ORDER BY id ASC").fetchall()
    groups: dict[str, list[str]] = {}
    for row in rows:
        g = str(row["group_name"] or "expense").strip() or "expense"
        groups.setdefault(g, []).append(str(row["name"]))
    return groups


def _safe_get_banks_config() -> dict[str, Any]:
    try:
        from core.config_store import get_banks_config
        return get_banks_config()
    except Exception:
        return {"banks": [], "institution_short_names": {}}


def _safe_get_e_payments_config() -> dict[str, Any]:
    try:
        from core.config_store import get_e_payments_config
        return get_e_payments_config()
    except Exception:
        return {"providers": []}


def _safe_get_category_groups(db_path: str | Path | None = None) -> dict[str, list[str]]:
    if db_path is not None:
        try:
            db_groups = get_category_groups_from_db(db_path)
            if db_groups:
                return db_groups
        except Exception:
            pass
    try:
        from core.config_store import get_categories_config
        groups = get_categories_config().get("groups") or {}
        return groups if isinstance(groups, dict) else {}
    except Exception:
        return {}


def _safe_get_code_map(db_path: str | Path | None = None) -> dict[str, dict[str, str]]:
    if db_path is not None:
        try:
            return get_code_aliases_map(db_path)
        except Exception:
            pass
    try:
        from core.config_store import get_code_map_config
        return get_code_map_config()
    except Exception:
        return {}


def _builtin_rule_key(keyword: str, category: str, priority: int) -> str:
    return f"{keyword}|{category}|{priority}"


def get_category_rules_data(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, list[dict[str, Any]]]:
    """讀取 Python 內建分類規則（僅可停用／啟用）與使用者自訂規則（可新增／修改／停用／刪除）。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        state_rows = conn.execute(
            "SELECT rule_key, enabled, updated_at FROM builtin_rule_states"
        ).fetchall()
        custom_rows = conn.execute(
            """
            SELECT id, keyword, category, priority, enabled, created_at, updated_at
            FROM custom_category_rules
            ORDER BY priority ASC, id DESC
            """
        ).fetchall()

    states = {
        str(r["rule_key"]): (bool(r["enabled"]), str(r["updated_at"]))
        for r in state_rows
    }

    builtin_rules: list[dict[str, Any]] = []
    for rule in MERCHANT_RULES:
        rk = _builtin_rule_key(rule.keyword, rule.category, rule.priority)
        enabled, updated_at = states.get(rk, (True, ""))
        builtin_rules.append(
            {
                "rule_key": rk,
                "keyword": rule.keyword,
                "category": rule.category,
                "priority": int(rule.priority),
                "enabled": enabled,
                "source": "builtin",
                "readonly": True,
                "updated_at": updated_at,
            }
        )
    builtin_rules.sort(key=lambda r: (r["priority"], r["keyword"]))

    custom_rules = [
        {
            "id": int(r["id"]),
            "keyword": str(r["keyword"]),
            "category": str(r["category"]),
            "priority": int(r["priority"]),
            "enabled": bool(r["enabled"]),
            "source": "custom",
            "readonly": False,
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
        }
        for r in custom_rows
    ]
    return {"builtin_rules": builtin_rules, "custom_rules": custom_rules}


def toggle_builtin_rule(
    db_path: str | Path,
    rule_key: str,
    enabled: bool,
) -> dict[str, Any]:
    """停用或啟用 Python 內建規則（不允許刪除或修改規則內容）。"""
    valid_keys = {
        _builtin_rule_key(r.keyword, r.category, r.priority) for r in MERCHANT_RULES
    }
    if rule_key not in valid_keys:
        raise ValueError("找不到指定的內建規則，內建規則僅允許停用或啟用。")

    now_iso = datetime.now().isoformat(timespec="seconds")
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO builtin_rule_states (rule_key, enabled, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(rule_key) DO UPDATE SET
                enabled = excluded.enabled,
                updated_at = excluded.updated_at
            """,
            (rule_key, 1 if enabled else 0, now_iso),
        )
    return {"rule_key": rule_key, "enabled": bool(enabled), "updated_at": now_iso}


def save_custom_rule(
    db_path: str | Path,
    keyword: str,
    category: str,
    priority: int = 15,
    rule_id: int | None = None,
) -> dict[str, Any]:
    """新增或修改使用者自訂分類規則。"""
    kw = (keyword or "").strip()
    cat = (category or "").strip()
    if not kw:
        raise ValueError("關鍵字不可為空。")
    if cat not in ALL_CATEGORIES:
        raise ValueError(f"無效的分類：{cat}")
    prio = max(1, min(999, int(priority)))
    now_iso = datetime.now().isoformat(timespec="seconds")

    init_db(db_path)
    with get_connection(db_path) as conn:
        if rule_id is not None:
            existing = conn.execute(
                "SELECT id FROM custom_category_rules WHERE id = ?",
                (int(rule_id),),
            ).fetchone()
            if not existing:
                raise ValueError("找不到要修改的自訂規則（內建規則不可修改）。")
            conn.execute(
                """
                UPDATE custom_category_rules
                SET keyword = ?, category = ?, priority = ?, updated_at = ?
                WHERE id = ?
                """,
                (kw, cat, prio, now_iso, int(rule_id)),
            )
            return {"id": int(rule_id), "keyword": kw, "category": cat, "priority": prio, "action": "updated"}

        cur = conn.execute(
            """
            INSERT INTO custom_category_rules (keyword, category, priority, enabled, created_at, updated_at)
            VALUES (?, ?, ?, 1, ?, ?)
            """,
            (kw, cat, prio, now_iso, now_iso),
        )
        return {"id": int(cur.lastrowid), "keyword": kw, "category": cat, "priority": prio, "action": "created"}


def toggle_custom_rule(db_path: str | Path, rule_id: int, enabled: bool) -> dict[str, Any]:
    """停用或啟用使用者自訂規則。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    init_db(db_path)
    with get_connection(db_path) as conn:
        cur = conn.execute(
            "UPDATE custom_category_rules SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, now_iso, int(rule_id)),
        )
        if cur.rowcount == 0:
            raise ValueError("找不到指定的自訂規則。")
    return {"id": int(rule_id), "enabled": bool(enabled)}


def delete_custom_rule(db_path: str | Path, rule_id: int) -> dict[str, Any]:
    """刪除使用者自訂規則（不可用於刪除 Python 內建規則）。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM custom_category_rules WHERE id = ?",
            (int(rule_id),),
        )
        if cur.rowcount == 0:
            raise ValueError("找不到要刪除的自訂規則。")
    return {"id": int(rule_id), "deleted": True}


def _load_effective_rules_from_conn(
    conn: sqlite3.Connection,
    pending_action: dict[str, Any] | None = None,
) -> list[CategoryRule]:
    """組裝目前實際生效的分類規則清單（停用中的內建規則排除，啟用中的自訂規則合併）。"""
    state_rows = conn.execute(
        "SELECT rule_key, enabled FROM builtin_rule_states"
    ).fetchall()
    builtin_states: dict[str, bool] = {
        str(r["rule_key"]): bool(r["enabled"]) for r in state_rows
    }

    custom_rows = conn.execute(
        """
        SELECT id, keyword, category, priority, enabled
        FROM custom_category_rules
        ORDER BY priority ASC, id DESC
        """
    ).fetchall()
    custom_list: list[dict[str, Any]] = [
        {
            "id": int(r["id"]),
            "keyword": str(r["keyword"]),
            "category": str(r["category"]),
            "priority": int(r["priority"]),
            "enabled": bool(r["enabled"]),
        }
        for r in custom_rows
    ]

    if isinstance(pending_action, dict):
        act = str(pending_action.get("type") or "").strip()
        if act == "builtin_toggle":
            rk = str(pending_action.get("rule_key") or "")
            if rk:
                builtin_states[rk] = bool(pending_action.get("enabled"))
        elif act == "custom_toggle":
            rid = int(pending_action.get("id") or 0)
            for item in custom_list:
                if item["id"] == rid:
                    item["enabled"] = bool(pending_action.get("enabled"))
                    break
        elif act == "custom_delete":
            rid = int(pending_action.get("id") or 0)
            custom_list = [item for item in custom_list if item["id"] != rid]
        elif act == "custom_save":
            kw = str(pending_action.get("keyword") or "").strip()
            cat = str(pending_action.get("category") or "").strip()
            prio = max(1, min(999, int(pending_action.get("priority") or 15)))
            rid_raw = pending_action.get("id")
            if kw and cat:
                if rid_raw is not None and str(rid_raw).strip() != "":
                    rid = int(rid_raw)
                    for item in custom_list:
                        if item["id"] == rid:
                            item["keyword"] = kw
                            item["category"] = cat
                            item["priority"] = prio
                            break
                else:
                    custom_list.append(
                        {
                            "id": -1,
                            "keyword": kw,
                            "category": cat,
                            "priority": prio,
                            "enabled": True,
                        }
                    )

    effective: list[CategoryRule] = []
    for item in custom_list:
        if item["enabled"] and item["keyword"].strip():
            effective.append(
                CategoryRule(
                    keyword=item["keyword"].strip(),
                    category=item["category"].strip(),
                    priority=int(item["priority"]),
                )
            )
    for rule in MERCHANT_RULES:
        rk = _builtin_rule_key(rule.keyword, rule.category, rule.priority)
        if builtin_states.get(rk, True):
            effective.append(rule)

    effective.sort(key=lambda r: (r.priority, r.keyword))
    return effective


def preview_rules_application(
    db_path: str | Path = DEFAULT_DB_PATH,
    pending_action: dict[str, Any] | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """預覽目前（或試算中的）規則套用至所有過往交易後的分類變動。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        effective_rules = _load_effective_rules_from_conn(conn, pending_action=pending_action)
        rows = conn.execute(
            """
            SELECT
                t.id, t.tx_datetime, t.tx_type, t.amount, t.merchant_name,
                t.location, t.raw_description, t.category, t.is_internal_transfer,
                ov.category AS ov_category
            FROM e_ticket_transactions t
            LEFT JOIN transaction_overrides ov ON ov.tx_id = t.id
            ORDER BY t.tx_datetime DESC, t.id DESC
            """
        ).fetchall()

    changes: list[dict[str, Any]] = []
    skipped_manual = 0
    total_changed = 0

    for row in rows:
        if row["ov_category"] is not None and str(row["ov_category"]).strip() != "":
            skipped_manual += 1
            continue
        amt = Decimal(str(row["amount"]))
        haystack = f"{row['merchant_name']} {row['location']} {row['raw_description']}"
        new_cat, _ = classify_transaction(
            haystack,
            amt,
            tx_type=str(row["tx_type"] or ""),
            rules=effective_rules,
            transfer_evidence=bool(row["is_internal_transfer"]),
        )
        old_cat = str(row["category"] or CAT_UNCATEGORIZED)
        if new_cat != old_cat:
            total_changed += 1
            if len(changes) < limit:
                changes.append(
                    {
                        "id": int(row["id"]),
                        "tx_datetime": str(row["tx_datetime"]),
                        "merchant_name": str(row["merchant_name"] or ""),
                        "raw_description": str(row["raw_description"] or ""),
                        "amount": float(amt),
                        "old_category": old_cat,
                        "new_category": new_cat,
                    }
                )

    return {
        "total_checked": len(rows),
        "changed_count": total_changed,
        "skipped_manual": skipped_manual,
        "changes": changes,
        "truncated": total_changed > len(changes),
    }


def apply_rules_to_existing_transactions(
    db_path: str | Path = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """將目前生效的規則套用至所有未手動覆寫分類的過往交易紀錄。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        effective_rules = _load_effective_rules_from_conn(conn)
        rows = conn.execute(
            """
            SELECT
                t.id, t.tx_type, t.amount, t.merchant_name,
                t.location, t.raw_description, t.category, t.is_internal_transfer,
                ov.category AS ov_category
            FROM e_ticket_transactions t
            LEFT JOIN transaction_overrides ov ON ov.tx_id = t.id
            """
        ).fetchall()

        updated_count = 0
        skipped_manual = 0
        for row in rows:
            if row["ov_category"] is not None and str(row["ov_category"]).strip() != "":
                skipped_manual += 1
                continue
            amt = Decimal(str(row["amount"]))
            haystack = f"{row['merchant_name']} {row['location']} {row['raw_description']}"
            new_cat, eff_internal = classify_transaction(
                haystack,
                amt,
                tx_type=str(row["tx_type"] or ""),
                rules=effective_rules,
                transfer_evidence=bool(row["is_internal_transfer"]),
            )
            old_cat = str(row["category"] or CAT_UNCATEGORIZED)
            old_int = bool(row["is_internal_transfer"])
            if new_cat != old_cat or (eff_internal != old_int and not old_int):
                conn.execute(
                    "UPDATE e_ticket_transactions SET category = ?, is_internal_transfer = ? WHERE id = ?",
                    (new_cat, int(eff_internal or old_int), int(row["id"])),
                )
                updated_count += 1

    return {
        "total_checked": len(rows),
        "updated_count": updated_count,
        "skipped_manual": skipped_manual,
    }


def build_code_map_from_overrides(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, dict[str, str]]:
    """從手動編輯紀錄 (`transaction_overrides`) 彙整唯一代碼對照表（僅含 YouBike；公車為站序非唯一代碼，不自動套用）。"""
    init_db(db_path)
    code_map: dict[str, dict[str, str]] = {"YOUBIKE": {}}
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.tx_type, t.merchant_name, t.location, t.extra_json, ov.meta_json
            FROM transaction_overrides ov
            JOIN e_ticket_transactions t ON ov.tx_id = t.id
            WHERE ov.meta_json IS NOT NULL AND ov.meta_json != '{}'
            ORDER BY ov.updated_at ASC
            """
        ).fetchall()

    for row in rows:
        try:
            ov_meta = json.loads(row["meta_json"] or "{}")
            if not isinstance(ov_meta, dict):
                continue
        except json.JSONDecodeError:
            continue
        try:
            extra = json.loads(row["extra_json"] or "{}")
            if not isinstance(extra, dict):
                extra = {}
        except json.JSONDecodeError:
            extra = {}

        place_candidate = str(row["location"] or row["merchant_name"] or "")
        domain_name = str(extra.get("domain_name") or "")
        tinfo = parse_transit_info(
            place_candidate,
            str(row["tx_type"] or ""),
            domain_name,
            youbike_aliases={},
        )

        yb_alias = str(ov_meta.get("youbike_return_alias") or "").strip()
        if yb_alias and tinfo.station_code:
            code_map["YOUBIKE"][tinfo.station_code.upper()] = yb_alias

    return {ns: mapping for ns, mapping in code_map.items() if mapping}


def save_code_map_json(
    db_path: str | Path = DEFAULT_DB_PATH,
    out_path: str | Path = Path("data") / "code_map.json",
) -> dict[str, Any]:
    """將手動編輯彙整出的對照表合併寫入 `data/code_map.json`。"""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    existing: dict[str, dict[str, str]] = {}
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for ns, mapping in raw.items():
                    if isinstance(mapping, dict):
                        existing[str(ns).upper()] = {
                            str(k).upper(): str(v).strip()
                            for k, v in mapping.items()
                            if str(k).strip() and str(v).strip()
                        }
        except Exception:
            existing = {}

    generated = build_code_map_from_overrides(db_path)
    added_or_updated = 0
    for ns, mapping in generated.items():
        bucket = existing.setdefault(ns, {})
        for code, label in mapping.items():
            if bucket.get(code) != label:
                bucket[code] = label
                added_or_updated += 1

    target.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    total_entries = sum(len(v) for v in existing.values())
    return {
        "path": str(target),
        "updated_count": added_or_updated,
        "total_entries": total_entries,
        "code_map": existing,
    }


def ensure_securities_account(
    conn: sqlite3.Connection,
    inst_code: str,
    inst_name: str,
    masked_no: str,
    alias: str | None = None,
    account_key_hash: str | None = None,
) -> int:
    """確保證券機構與指定帳戶存在（優先以機構＋全碼雜湊識別同一性），回傳 account_id。"""
    conn.execute(
        """
        INSERT OR IGNORE INTO institutions (code, name, inst_type)
        VALUES (?, ?, 'securities')
        """,
        (inst_code, inst_name),
    )
    inst_row = conn.execute(
        "SELECT id FROM institutions WHERE code = ?",
        (inst_code,),
    ).fetchone()
    inst_id = int(inst_row["id"])

    existing_id = _find_and_maybe_upgrade_account(
        conn,
        inst_id,
        "securities",
        masked_no,
        account_key_hash=account_key_hash,
    )
    if existing_id is not None:
        return existing_id

    display_alias = alias.strip() if alias and alias.strip() else f"{inst_name} ({masked_no})"
    key_hash = (account_key_hash or "").strip() or None
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO accounts (institution_id, account_type, currency, alias, masked_no, account_key_hash)
        VALUES (?, 'securities', 'TWD', ?, ?, ?)
        """,
        (inst_id, display_alias, masked_no, key_hash),
    )
    if cur.rowcount and cur.lastrowid:
        return int(cur.lastrowid)
    if key_hash:
        acc_row = conn.execute(
            """
            SELECT id FROM accounts
            WHERE institution_id = ? AND account_type = 'securities' AND account_key_hash = ?
            """,
            (inst_id, key_hash),
        ).fetchone()
    else:
        acc_row = conn.execute(
            """
            SELECT id FROM accounts
            WHERE institution_id = ? AND account_type = 'securities' AND masked_no = ?
            """,
            (inst_id, masked_no),
        ).fetchone()
    return int(acc_row["id"])


def upsert_securities_positions(
    conn: sqlite3.Connection,
    account_id: int,
    positions: list[dict[str, Any]],
    latest_balance: Decimal | None = None,
    sync_log_id: int | None = None,
) -> int:
    """以最新快照覆寫指定證券帳戶的庫存，並以持股總市值更新 accounts.last_balance。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    conn.execute("DELETE FROM securities_positions WHERE account_id = ?", (account_id,))
    count = 0
    total_market_value = Decimal("0")
    for p in positions:
        code = str(p.get("code") or "").strip()
        if not code:
            continue
        qty_shares = int(p.get("quantity_shares") or 0)
        last_price_str = str(p.get("last_price") or "0")
        try:
            total_market_value += Decimal(last_price_str) * Decimal(qty_shares)
        except Exception:
            pass
        conn.execute(
            """
            INSERT INTO securities_positions (
                account_id, code, direction, quantity_shares,
                avg_price, last_price, pnl, yd_quantity, cond, snapshot_at, sync_log_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                code,
                str(p.get("direction") or "Buy"),
                qty_shares,
                str(p.get("avg_price") or "0"),
                last_price_str,
                str(p.get("pnl") or "0"),
                int(p.get("yd_quantity") or 0),
                str(p.get("cond") or "Cash"),
                now_iso,
                sync_log_id,
            ),
        )
        count += 1

    # 證券戶餘額固定以「持股總市值」表示；交割戶餘額由銀行同步端負責
    effective_balance = total_market_value if latest_balance is None else latest_balance
    conn.execute(
        "UPDATE accounts SET last_balance = ?, last_synced_at = ? WHERE id = ?",
        (str(effective_balance), now_iso, account_id),
    )
    return count


def upsert_securities_settlements(
    conn: sqlite3.Connection,
    account_id: int,
    settlements: list[dict[str, Any]],
    sync_log_id: int | None = None,
) -> int:
    """更新指定證券帳戶的交割款資訊（T+0 / T+1 / T+2）。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    conn.execute("DELETE FROM securities_settlements WHERE account_id = ?", (account_id,))
    count = 0
    for s in settlements:
        settle_day = str(s.get("settle_day") or "").strip()
        slot = str(s.get("slot") or "").strip()
        if not settle_day or not slot:
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO securities_settlements (
                account_id, settle_day, amount, slot, synced_at, sync_log_id
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (account_id, settle_day, str(s.get("amount") or "0"), slot, now_iso, sync_log_id),
        )
        count += 1
    return count


def insert_securities_profit_loss(
    conn: sqlite3.Connection,
    account_id: int,
    rows: list[dict[str, Any]],
    sync_log_id: int | None = None,
) -> tuple[int, int]:
    """以 dedup_hash 去重寫入已實現損益紀錄，回傳 (新增筆數, 略過筆數)。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    inserted = 0
    skipped = 0
    for row in rows:
        dedup_hash = str(row.get("dedup_hash") or "").strip()
        if not dedup_hash:
            skipped += 1
            continue
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO securities_profit_loss (
                account_id, trade_date, code, seqno, dseq, quantity,
                price, pnl, pr_ratio, cond, fee, tax, cost,
                dedup_hash, raw_json, synced_at, sync_log_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                str(row.get("trade_date") or ""),
                str(row.get("code") or ""),
                str(row.get("seqno") or ""),
                str(row.get("dseq") or ""),
                int(row.get("quantity") or 0),
                str(row.get("price") or "0"),
                str(row.get("pnl") or "0"),
                str(row.get("pr_ratio") or "0"),
                str(row.get("cond") or "Cash"),
                str(row.get("fee") or "0"),
                str(row.get("tax") or "0"),
                str(row.get("cost") or "0"),
                dedup_hash,
                str(row.get("raw_json") or "{}"),
                now_iso,
                sync_log_id,
            ),
        )
        if cur.rowcount == 1:
            inserted += 1
        else:
            skipped += 1
    return inserted, skipped


def upsert_stock_names(conn: sqlite3.Connection, mapping: dict[str, str]) -> int:
    """寫入或更新股票代號與中文名稱對照表。"""
    if not mapping:
        return 0
    now_iso = datetime.now().isoformat(timespec="seconds")
    count = 0
    for raw_code, raw_name in mapping.items():
        code = str(raw_code or "").strip()
        name = str(raw_name or "").strip()
        if not code or not name or name == code:
            continue
        conn.execute(
            """
            INSERT INTO stock_name_map (code, name, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                name = excluded.name,
                updated_at = excluded.updated_at
            """,
            (code, name, now_iso),
        )
        count += 1
    return count


def insert_securities_trades(
    conn: sqlite3.Connection,
    account_id: int,
    rows: list[dict[str, Any]],
    sync_log_id: int | None = None,
) -> tuple[int, int]:
    """以 dedup_hash 去重寫入證券買賣成交紀錄（供交割款對照），回傳 (新增筆數, 略過筆數)。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    inserted = 0
    skipped = 0
    for row in rows:
        dedup_hash = str(row.get("dedup_hash") or "").strip()
        if not dedup_hash:
            skipped += 1
            continue
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO securities_trades (
                account_id, trade_date, trade_datetime, code, action,
                quantity_shares, price, amount, order_no, deal_seq,
                order_type, cond, dedup_hash, raw_json, synced_at, sync_log_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                str(row.get("trade_date") or ""),
                str(row.get("trade_datetime") or ""),
                str(row.get("code") or ""),
                str(row.get("action") or ""),
                int(row.get("quantity_shares") or 0),
                str(row.get("price") or "0"),
                str(row.get("amount") or "0"),
                str(row.get("order_no") or ""),
                str(row.get("deal_seq") or ""),
                str(row.get("order_type") or ""),
                str(row.get("cond") or "Cash"),
                dedup_hash,
                str(row.get("raw_json") or "{}"),
                now_iso,
                sync_log_id,
            ),
        )
        if cur.rowcount == 1:
            inserted += 1
        else:
            skipped += 1
    return inserted, skipped


def get_securities_data(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, list[dict[str, Any]]]:
    """讀取所有證券帳戶的庫存、交割款、買賣成交紀錄與已實現損益資料（含股票名稱對照）。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        accounts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.id, a.alias, a.masked_no, a.currency, a.last_balance, a.last_synced_at,
                       i.code AS institution_code, i.name AS institution_name
                FROM accounts a
                JOIN institutions i ON a.institution_id = i.id
                WHERE a.account_type = 'securities'
                ORDER BY a.id ASC
                """
            ).fetchall()
        ]
        positions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.*, COALESCE(sn.name, '') AS stock_name,
                       a.alias AS account_alias, a.masked_no, i.name AS institution_name
                FROM securities_positions p
                JOIN accounts a ON p.account_id = a.id
                JOIN institutions i ON a.institution_id = i.id
                LEFT JOIN stock_name_map sn ON sn.code = p.code
                ORDER BY p.account_id ASC, p.code ASC
                """
            ).fetchall()
        ]
        settlements = [
            dict(r)
            for r in conn.execute(
                """
                SELECT s.*, a.alias AS account_alias, a.masked_no, i.name AS institution_name
                FROM securities_settlements s
                JOIN accounts a ON s.account_id = a.id
                JOIN institutions i ON a.institution_id = i.id
                ORDER BY s.account_id ASC, s.settle_day ASC, s.slot ASC
                """
            ).fetchall()
        ]
        trades = [
            dict(r)
            for r in conn.execute(
                """
                SELECT tr.*, COALESCE(sn.name, '') AS stock_name,
                       a.alias AS account_alias, a.masked_no, i.name AS institution_name
                FROM securities_trades tr
                JOIN accounts a ON tr.account_id = a.id
                JOIN institutions i ON a.institution_id = i.id
                LEFT JOIN stock_name_map sn ON sn.code = tr.code
                ORDER BY tr.trade_datetime DESC, tr.id DESC
                LIMIT 500
                """
            ).fetchall()
        ]
        profit_loss = [
            dict(r)
            for r in conn.execute(
                """
                SELECT pl.*, COALESCE(sn.name, '') AS stock_name,
                       a.alias AS account_alias, a.masked_no, i.name AS institution_name
                FROM securities_profit_loss pl
                JOIN accounts a ON pl.account_id = a.id
                JOIN institutions i ON a.institution_id = i.id
                LEFT JOIN stock_name_map sn ON sn.code = pl.code
                ORDER BY pl.trade_date DESC, pl.id DESC
                LIMIT 500
                """
            ).fetchall()
        ]
    return {
        "accounts": accounts,
        "positions": positions,
        "settlements": settlements,
        "trades": trades,
        "profit_loss": profit_loss,
    }


def ensure_bank_account(
    conn: sqlite3.Connection,
    inst_code: str,
    inst_name: str,
    masked_no: str,
    alias: str | None = None,
    account_type: str = "bank",
    account_key_hash: str | None = None,
    currency: str = "TWD",
) -> int:
    """確保銀行／郵局機構與指定帳戶存在（優先以機構＋全碼雜湊＋幣別識別同一性），回傳 account_id。"""
    cur_code = str(currency or "TWD").strip().upper() or "TWD"
    conn.execute(
        """
        INSERT OR IGNORE INTO institutions (code, name, inst_type)
        VALUES (?, ?, 'bank')
        """,
        (inst_code, inst_name),
    )
    inst_row = conn.execute(
        "SELECT id FROM institutions WHERE code = ?",
        (inst_code,),
    ).fetchone()
    inst_id = int(inst_row["id"])

    existing_id = _find_and_maybe_upgrade_account(
        conn,
        inst_id,
        account_type,
        masked_no,
        account_key_hash=account_key_hash,
    )
    if existing_id is not None:
        return existing_id

    display_alias = alias.strip() if alias and alias.strip() else f"{inst_name} ({masked_no})"
    key_hash = (account_key_hash or "").strip() or None
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO accounts (institution_id, account_type, currency, alias, masked_no, account_key_hash)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (inst_id, account_type, cur_code, display_alias, masked_no, key_hash),
    )
    if cur.rowcount and cur.lastrowid:
        return int(cur.lastrowid)
    if key_hash:
        acc_row = conn.execute(
            """
            SELECT id FROM accounts
            WHERE institution_id = ? AND account_type = ? AND currency = ? AND account_key_hash = ?
            """,
            (inst_id, account_type, cur_code, key_hash),
        ).fetchone()
    else:
        acc_row = conn.execute(
            """
            SELECT id FROM accounts
            WHERE institution_id = ? AND account_type = ? AND currency = ? AND masked_no = ?
            """,
            (inst_id, account_type, cur_code, masked_no),
        ).fetchone()
    return int(acc_row["id"])


def _normalize_account_match_key(value: str) -> str:
    return "".join(ch for ch in str(value or "").strip().upper() if ch not in " \t\u3000")


def resolve_bank_counterparty_alias(
    aliases: list[dict[str, Any]],
    bank_code: str,
    account_no: str,
) -> dict[str, Any] | None:
    """依銀行代碼與帳號（支援跨銀行代碼與 * 萬用字元比對）找出最佳全局對方戶名規則。"""
    acct = _normalize_account_match_key(account_no)
    if not acct:
        return None
    bcode = str(bank_code or "").strip().upper()
    acct_num = acct.lstrip("0") if acct.isdigit() else ""

    import fnmatch

    best_score: tuple[int, int, int] | None = None
    best_match: dict[str, Any] | None = None
    for row in aliases:
        pat = _normalize_account_match_key(str(row.get("account_pattern") or ""))
        if not pat:
            continue
        r_bank = str(row.get("bank_code") or "").strip().upper()
        pat_num = pat.lstrip("0") if pat.isdigit() else ""

        matched = False
        is_exact = 0
        if acct == pat or (acct_num and pat_num and acct_num == pat_num):
            matched = True
            is_exact = 2
        elif "*" in pat and fnmatch.fnmatchcase(acct, pat):
            matched = True
            is_exact = 1
        elif "*" in acct and fnmatch.fnmatchcase(pat, acct):
            matched = True
            is_exact = 1

        if not matched:
            continue

        # 優先順序：同銀行代碼 > 未指定銀行代碼 > 跨銀行代碼（仍允許比對）
        if r_bank and bcode and r_bank == bcode:
            bank_exact = 2
        elif not r_bank:
            bank_exact = 1
        else:
            bank_exact = 0
        non_wild_len = len(pat.replace("*", ""))
        score = (is_exact, bank_exact, non_wild_len)
        if best_score is None or score > best_score:
            best_score = score
            best_match = row
    return best_match


def list_bank_counterparty_aliases(
    db_path: str | Path = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, bank_code, account_pattern, alias, note,
                   is_own_account, source_account_id, default_category, updated_at
            FROM bank_counterparty_aliases
            ORDER BY is_own_account DESC, bank_code ASC, account_pattern ASC, id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_bank_counterparty_alias(
    db_path: str | Path,
    bank_code: str,
    account_pattern: str,
    alias: str,
    note: str = "",
    is_own_account: bool = False,
    source_account_id: int | None = None,
    default_category: str = "",
) -> dict[str, Any]:
    init_db(db_path)
    bcode = str(bank_code or "").strip().upper()
    pat = _normalize_account_match_key(account_pattern)
    alias_clean = str(alias or "").strip()
    note_clean = str(note or "").strip()
    is_own_int = 1 if is_own_account else 0
    def_cat = str(default_category or "").strip()
    if is_own_int and not def_cat:
        def_cat = "帳戶互轉"
    if not pat:
        raise ValueError("請輸入帳號或模糊比對樣式（例如 0035*****03484）。")
    if not alias_clean:
        raise ValueError("請輸入對方戶名／顯示名稱。")

    now_iso = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO bank_counterparty_aliases (
                bank_code, account_pattern, alias, note,
                is_own_account, source_account_id, default_category, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bank_code, account_pattern) DO UPDATE SET
                alias = excluded.alias,
                note = excluded.note,
                is_own_account = excluded.is_own_account,
                source_account_id = excluded.source_account_id,
                default_category = excluded.default_category,
                updated_at = excluded.updated_at
            """,
            (bcode, pat, alias_clean, note_clean, is_own_int, source_account_id, def_cat, now_iso),
        )
        row = conn.execute(
            """
            SELECT id, bank_code, account_pattern, alias, note,
                   is_own_account, source_account_id, default_category, updated_at
            FROM bank_counterparty_aliases
            WHERE bank_code = ? AND account_pattern = ?
            """,
            (bcode, pat),
        ).fetchone()
    return dict(row)


def delete_bank_counterparty_alias(
    db_path: str | Path,
    alias_id: int,
) -> dict[str, Any]:
    init_db(db_path)
    aid = int(alias_id)
    with get_connection(db_path) as conn:
        cur = conn.execute("DELETE FROM bank_counterparty_aliases WHERE id = ?", (aid,))
        if cur.rowcount == 0:
            raise ValueError("找不到指定的對方戶名設定。")
    return {"deleted_id": aid}


def insert_bank_transactions(
    conn: sqlite3.Connection,
    account_id: int,
    rows: list[dict[str, Any]],
    latest_balance: Decimal | None = None,
    sync_log_id: int | None = None,
) -> tuple[int, int]:
    """依 (account_id, dedup_hash) 去重寫入銀行／郵局交易明細，並更新帳戶餘額，回傳 (新增筆數, 略過筆數)。"""
    now_iso = datetime.now().isoformat(timespec="seconds")
    inserted = 0
    skipped = 0
    for row in rows:
        dedup_hash = str(row.get("dedup_hash") or "").strip()
        if not dedup_hash:
            skipped += 1
            continue
        exists = conn.execute(
            "SELECT 1 FROM bank_transactions WHERE account_id = ? AND dedup_hash = ? LIMIT 1",
            (account_id, dedup_hash),
        ).fetchone()
        if exists is not None:
            skipped += 1
            continue
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO bank_transactions (
                account_id, tx_date, tx_datetime, summary, reversal_mark,
                withdrawal, deposit, amount, balance_after, remark, memo,
                counterparty_bank_code, counterparty_bank_name,
                counterparty_account, counterparty_name, branch_code, check_no,
                machine_bank_code, machine_id, fee, tx_seq,
                category, is_internal_transfer, raw_json, dedup_hash, created_at, sync_log_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                str(row.get("tx_date") or ""),
                str(row.get("tx_datetime") or ""),
                str(row.get("summary") or ""),
                str(row.get("reversal_mark") or ""),
                str(row.get("withdrawal") or "0"),
                str(row.get("deposit") or "0"),
                str(row.get("amount") or "0"),
                None if row.get("balance_after") is None else str(row.get("balance_after")),
                str(row.get("remark") or ""),
                str(row.get("memo") or ""),
                str(row.get("counterparty_bank_code") or ""),
                str(row.get("counterparty_bank_name") or ""),
                str(row.get("counterparty_account") or ""),
                str(row.get("counterparty_name") or ""),
                str(row.get("branch_code") or ""),
                str(row.get("check_no") or ""),
                str(row.get("machine_bank_code") or ""),
                str(row.get("machine_id") or ""),
                str(row.get("fee") or "0"),
                str(row.get("tx_seq") or ""),
                str(row.get("category") or CAT_UNCATEGORIZED),
                int(bool(row.get("is_internal_transfer", False))),
                str(row.get("raw_json") or "{}"),
                dedup_hash,
                now_iso,
                sync_log_id,
            ),
        )
        if cur.rowcount == 1:
            inserted += 1
        else:
            skipped += 1

    if latest_balance is not None:
        conn.execute(
            "UPDATE accounts SET last_balance = ?, last_synced_at = ? WHERE id = ?",
            (str(latest_balance), now_iso, account_id),
        )
    else:
        conn.execute(
            "UPDATE accounts SET last_synced_at = ? WHERE id = ?",
            (now_iso, account_id),
        )
    return inserted, skipped


def get_bank_data(
    db_path: str | Path = DEFAULT_DB_PATH,
    extra_own_aliases: list[dict[str, Any]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """讀取所有銀行／郵局帳戶、全局對方戶名規則與交易明細（動態套用對方戶名模糊比對）。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        accounts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.id, a.alias, a.masked_no, a.currency, a.last_balance, a.last_synced_at,
                       i.code AS institution_code, i.name AS institution_name
                FROM accounts a
                JOIN institutions i ON a.institution_id = i.id
                WHERE i.inst_type = 'bank' OR a.account_type IN ('bank', 'savings')
                ORDER BY a.id ASC
                """
            ).fetchall()
        ]
        aliases = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, bank_code, account_pattern, alias, note,
                       is_own_account, source_account_id, default_category, updated_at
                FROM bank_counterparty_aliases
                ORDER BY is_own_account DESC, bank_code ASC, account_pattern ASC, id ASC
                """
            ).fetchall()
        ]
        transactions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT bt.*, a.alias AS account_alias, a.masked_no,
                       i.code AS institution_code, i.name AS institution_name
                FROM bank_transactions bt
                JOIN accounts a ON bt.account_id = a.id
                JOIN institutions i ON a.institution_id = i.id
                ORDER BY bt.tx_datetime DESC, bt.id DESC
                LIMIT 1000
                """
            ).fetchall()
        ]

    # 合併本人帳戶（含保險箱解鎖之全碼與既有 masked_no 回退）供戶名辨識自動對照
    lookup_aliases: list[dict[str, Any]] = list(aliases)
    if extra_own_aliases:
        lookup_aliases.extend(extra_own_aliases)
    for acc in accounts:
        masked_no = str(acc.get("masked_no") or "").strip()
        if not masked_no:
            continue
        lookup_aliases.append(
            {
                "id": None,
                "bank_code": str(acc.get("institution_code") or "").strip(),
                "account_pattern": masked_no,
                "alias": str(acc.get("alias") or "").strip(),
                "note": "已同步本人帳戶",
                "is_own_account": 1,
                "source_account_id": int(acc["id"]),
                "default_category": "帳戶互轉",
            }
        )

    for tx in transactions:
        bcode = str(tx.get("counterparty_bank_code") or "")
        acct = str(tx.get("counterparty_account") or "")
        branch = str(tx.get("branch_code") or "")
        inst_code = str(tx.get("institution_code") or "700")
        matched = resolve_bank_counterparty_alias(lookup_aliases, bcode, acct) if acct else None
        if not matched and branch:
            matched = resolve_bank_counterparty_alias(aliases, inst_code, branch)
        if matched:
            tx["resolved_counterparty_name"] = str(matched.get("alias") or "")
            raw_id = matched.get("id")
            tx["counterparty_alias_id"] = int(raw_id) if raw_id is not None else None
            tx["counterparty_alias_pattern"] = str(matched.get("account_pattern") or "")
            tx["counterparty_is_own_account"] = bool(matched.get("is_own_account"))
            tx["counterparty_default_category"] = str(matched.get("default_category") or "")
            if tx["counterparty_is_own_account"]:
                def_cat = tx["counterparty_default_category"] or "帳戶互轉"
                if not tx.get("category") or tx.get("category") == "尚未分類":
                    tx["category"] = def_cat
                    tx["is_internal_transfer"] = 1
        else:
            tx["resolved_counterparty_name"] = str(tx.get("counterparty_name") or "")
            tx["counterparty_alias_id"] = None
            tx["counterparty_alias_pattern"] = ""
            tx["counterparty_is_own_account"] = False
            tx["counterparty_default_category"] = ""

    return {
        "accounts": accounts,
        "aliases": aliases,
        "transactions": transactions,
    }


def rename_account(
    db_path: str | Path,
    account_id: int,
    new_alias: str,
) -> dict[str, Any]:
    """更新帳戶顯示名稱（accounts.alias）。"""
    alias = str(new_alias or "").strip()
    if not alias:
        raise ValueError("帳戶名稱不可為空。")
    init_db(db_path)
    with get_connection(db_path) as conn:
        cur = conn.execute(
            "UPDATE accounts SET alias = ? WHERE id = ?",
            (alias, int(account_id)),
        )
        if cur.rowcount == 0:
            raise ValueError(f"找不到帳戶 ID：{account_id}")
        conn.commit()
    return {"account_id": int(account_id), "alias": alias}


def update_bank_tx_user_note(
    db_path: str | Path,
    bank_tx_id: int,
    user_note: str,
) -> dict[str, Any]:
    """更新銀行交易明細的個人備註（bank_transactions.user_note）。"""
    note = str(user_note or "").strip()
    init_db(db_path)
    with get_connection(db_path) as conn:
        cur = conn.execute(
            "UPDATE bank_transactions SET user_note = ? WHERE id = ?",
            (note, int(bank_tx_id)),
        )
        if cur.rowcount == 0:
            raise ValueError(f"找不到銀行交易 ID：{bank_tx_id}")
        conn.commit()
    return {"bank_tx_id": int(bank_tx_id), "user_note": note}


BANK_TX_EDITABLE_FIELDS: tuple[str, ...] = (
    "category",
    "summary",
    "actual_merchant",
    "actual_branch",
    "counterparty_bank_code",
    "counterparty_bank_name",
    "counterparty_account",
    "counterparty_name",
    "branch_code",
    "check_no",
    "machine_bank_code",
    "machine_id",
    "fee",
    "tx_seq",
    "remark",
    "memo",
    "user_note",
    "is_internal_transfer",
)


def update_bank_tx_fields(
    db_path: str | Path,
    bank_tx_id: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    """更新銀行交易明細的結構化／分類／備註欄位（不動原始 raw_json 與 dedup_hash）。"""
    updates: list[str] = []
    params: list[Any] = []
    changed: list[str] = []
    for key in BANK_TX_EDITABLE_FIELDS:
        if key in fields:
            raw_v = fields.get(key)
            if key == "is_internal_transfer":
                val: Any = 1 if str(raw_v).strip().lower() in ("1", "true", "yes") else 0
            else:
                val = str(raw_v if raw_v is not None else "").strip()
            updates.append(f"{key} = ?")
            params.append(val)
            changed.append(key)
    if not updates:
        raise ValueError("未提供任何可更新的欄位。")
    init_db(db_path)
    params.append(int(bank_tx_id))
    with get_connection(db_path) as conn:
        cur = conn.execute(
            f"UPDATE bank_transactions SET {', '.join(updates)} WHERE id = ?",
            params,
        )
        if cur.rowcount == 0:
            raise ValueError(f"找不到銀行交易 ID：{bank_tx_id}")
        conn.commit()
    return {"bank_tx_id": int(bank_tx_id), "changed_fields": changed}
