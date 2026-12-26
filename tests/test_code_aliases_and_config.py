"""設定單一來源、SQLite code_aliases 即時套用、分類群組、索引與外鍵測試。"""

from pathlib import Path

import pytest

from core.categories import MERCHANT_RULES
from core.db import (
    compute_account_key_hash,
    delete_code_alias,
    ensure_bank_account,
    get_category_groups_from_db,
    get_code_aliases_map,
    get_connection,
    get_dashboard_data,
    init_db,
    insert_bank_transactions,
    update_transaction_override,
    upsert_code_alias,
)
from core.institutions import BANKS, get_institution
from web.dashboard import render_dashboard_html


def test_banks_and_institutions_single_source() -> None:
    assert len(BANKS) >= 37
    for code in ("054", "700", "9A00", "812"):
        inst = get_institution(code)
        assert inst is not None, f"missing institution {code}"
        assert inst.name.strip() != ""


def test_merchant_rules_loaded_from_categories_json() -> None:
    assert len(MERCHANT_RULES) >= 300
    assert all(r.keyword and r.category for r in MERCHANT_RULES)


def test_db_indexes_and_fk_created(tmp_path: Path) -> None:
    db_path = tmp_path / "idx_test.db"
    init_db(db_path)
    expected = {
        "idx_btx_account_dt",
        "idx_btx_sync_log",
        "idx_etx_account_dt",
        "idx_etx_sync_log",
        "idx_sec_pl_account_dt",
        "idx_sec_settle_account_day",
        "idx_sec_trades_account_dt",
        "idx_sync_logs_time",
        "idx_tx_hist_tx_id",
    }
    with get_connection(db_path) as conn:
        found = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"
            ).fetchall()
        }
        assert expected.issubset(found)

        # account_display_order 應有指向 accounts(id) 的外鍵
        with pytest.raises(Exception):
            conn.execute(
                "INSERT INTO account_display_order (account_id, sort_order, updated_at) VALUES (999999, 1, '2026-12-26T00:00:00')"
            )


def test_code_aliases_crud_and_display_time_resolution(tmp_path: Path) -> None:
    db_path = tmp_path / "alias_test.db"
    init_db(db_path)

    with get_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO institutions (code, name, inst_type) VALUES ('EASYCARD', '悠遊卡', 'e_ticket')"
        )
        inst_id = conn.execute("SELECT id FROM institutions WHERE code = 'EASYCARD'").fetchone()[0]
        conn.execute(
            "INSERT INTO accounts (institution_id, account_type, currency, alias, masked_no) VALUES (?, 'e_ticket', 'TWD', '測試卡', '****5678')",
            (inst_id,),
        )
        acc_id = conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()[0]
        rows = [
            (
                acc_id,
                "2026-12-20T12:00:00",
                "扣款",
                "麥當勞 MOP-02",
                "麥當勞 MOP-02",
                "-120",
                "500",
                "飲食",
                0,
                "麥當勞 MOP-02",
                "h_mcd_1",
                "2026-12-20T12:05:00",
            ),
            (
                acc_id,
                "2026-12-20T13:00:00",
                "扣款",
                "統聯汽車客運股份有限公司-0034",
                "統聯汽車客運股份有限公司-0034",
                "-20",
                "480",
                "交通",
                0,
                "統聯汽車客運股份有限公司-0034",
                "h_bus_1",
                "2026-12-20T13:05:00",
            ),
            (
                acc_id,
                "2026-12-20T14:00:00",
                "扣款",
                "統一超商 測試店",
                "統一超商 測試店",
                "-55",
                "425",
                "飲食",
                0,
                "統一超商 測試店",
                "h_cvs_1",
                "2026-12-20T14:05:00",
            ),
        ]
        conn.executemany(
            """
            INSERT INTO e_ticket_transactions (
                account_id, tx_datetime, tx_type, merchant_name, location,
                amount, balance_after, category, is_internal_transfer,
                raw_description, dedup_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    upsert_code_alias(db_path, "MCDONALDS", "MOP-02", "麥當勞 範例門市")
    upsert_code_alias(db_path, "BUS", "0034", "範例站")
    upsert_code_alias(db_path, "CONVENIENCE", "測試店", "統一超商 範例完整門市")

    cm = get_code_aliases_map(db_path)
    assert cm["MCDONALDS"]["MOP-02"] == "麥當勞 範例門市"
    assert cm["BUS"]["0034"] == "範例站"
    assert cm["CONVENIENCE"]["測試店"] == "統一超商 範例完整門市"

    dash = get_dashboard_data(db_path)
    by_hash = {tx["dedup_hash"]: tx for tx in dash["transactions"]}
    assert by_hash["h_mcd_1"]["effective_merchant"] == "麥當勞 範例門市"
    assert by_hash["h_bus_1"]["effective_merchant"] == "統聯客運 範例站"
    assert by_hash["h_cvs_1"]["effective_merchant"] == "統一超商 範例完整門市"

    # 手動覆寫商家名稱優先權必須高於 code_aliases
    update_transaction_override(db_path, by_hash["h_mcd_1"]["id"], merchant_name="自訂麥當勞名稱")
    dash2 = get_dashboard_data(db_path)
    by_hash2 = {tx["dedup_hash"]: tx for tx in dash2["transactions"]}
    assert by_hash2["h_mcd_1"]["effective_merchant"] == "自訂麥當勞名稱"

    delete_code_alias(db_path, "CONVENIENCE", "測試店")
    assert "測試店" not in get_code_aliases_map(db_path).get("CONVENIENCE", {})


def test_category_groups_and_dashboard_html_payload(tmp_path: Path) -> None:
    db_path = tmp_path / "html_test.db"
    init_db(db_path)

    groups = get_category_groups_from_db(db_path)
    assert {"expense", "income", "transfer"}.issubset(groups.keys())

    data = get_dashboard_data(db_path)
    html = render_dashboard_html(data, editable=True, csrf_token="unit-test-token")
    for token in ('"banks_config"', '"category_groups"', '"code_map"'):
        assert token in html
    assert "台新國際商業銀行" in html


def test_ensure_bank_account_upgrades_mask_and_preserves_alias(tmp_path: Path) -> None:
    db_path = tmp_path / "acct_identity_test.db"
    init_db(db_path)

    key_a = compute_account_key_hash("700", "000119810")
    key_b = compute_account_key_hash("700", "000219810")
    assert key_a != key_b

    with get_connection(db_path) as conn:
        # 舊帳戶尚無 account_key_hash，且遮罩僅末 4 碼
        old_id = ensure_bank_account(conn, "700", "中華郵政（郵局）", "****9810", alias="存簿儲金")
        # 末 4 碼改為末 5 碼並帶入全碼雜湊後，應原地升級並補寫雜湊且保留原有 id 與 alias
        new_id = ensure_bank_account(
            conn,
            "700",
            "中華郵政（郵局）",
            "****19810",
            alias="中華郵政 (****19810)",
            account_key_hash=key_a,
        )
        assert new_id == old_id

        # 不同全碼但相同尾碼（****9810）必須視為不同帳戶，不可誤合併
        other_id = ensure_bank_account(
            conn,
            "700",
            "中華郵政（郵局）",
            "****29810",
            alias="另一帳戶",
            account_key_hash=key_b,
        )
        assert other_id != old_id

        # 相同全碼雜湊即使帶短尾碼也應對應回 old_id，不覆寫較長遮罩或自訂名稱
        short_id = ensure_bank_account(
            conn,
            "700",
            "中華郵政（郵局）",
            "****9810",
            alias="新預設名稱",
            account_key_hash=key_a,
        )
        assert short_id == old_id

        row = conn.execute(
            "SELECT id, alias, masked_no, account_key_hash FROM accounts WHERE id = ?",
            (old_id,),
        ).fetchone()
        assert row["alias"] == "存簿儲金"
        assert row["masked_no"] == "****19810"
        assert row["account_key_hash"] == key_a


def test_bank_dedup_hash_content_only_and_per_account_dedup(tmp_path: Path) -> None:
    from crawlers.bank_054_ktb import _compute_dedup_hash
    from crawlers.bank_700_post_office import _build_dedup_hash

    h1 = _build_dedup_hash(46, "2026-12-20T10:00:00", "跨行轉帳", "100", "0", "500", "007123", "備註", "摘要", 0)
    h2 = _build_dedup_hash(99, "2026-12-20T10:00:00", "跨行轉帳", "100", "0", "500", "007123", "備註", "摘要", 0)
    assert h1 == h2

    k1 = _compute_dedup_hash("****8665", "2026/12/20", "轉帳", "100", "", "500", "n", "m", "", 0)
    k2 = _compute_dedup_hash("****88665", "2026/12/20", "轉帳", "100", "", "500", "n", "m", "", 0)
    assert k1 == k2

    db_path = tmp_path / "per_acct_dedup.db"
    init_db(db_path)
    with get_connection(db_path) as conn:
        acc_id = ensure_bank_account(conn, "700", "中華郵政（郵局）", "****19810", alias="存簿儲金")
        sample = {
            "tx_date": "2026-12-20",
            "tx_datetime": "2026-12-20T10:00:00",
            "summary": "跨行轉帳",
            "withdrawal": "100",
            "deposit": "0",
            "amount": "-100",
            "balance_after": "500",
            "dedup_hash": h1,
        }
        ins1, skip1 = insert_bank_transactions(conn, acc_id, [sample])
        ins2, skip2 = insert_bank_transactions(conn, acc_id, [{**sample, "dedup_hash": h2}])
        assert (ins1, skip1) == (1, 0)
        assert (ins2, skip2) == (0, 1)


def test_schema_version_migration_and_downgrade_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    from core.migrations import SCHEMA_VERSION, get_schema_version, set_schema_version

    # 1. 全新 DB 初始化後應標記為最新 SCHEMA_VERSION
    fresh = tmp_path / "fresh_v.db"
    init_db(fresh)
    with get_connection(fresh) as conn:
        assert get_schema_version(conn) == SCHEMA_VERSION

    # 2. 既有舊版 v0 資料庫升級前會觸發備份並成功升級到 SCHEMA_VERSION
    legacy = tmp_path / "legacy_v0.db"
    with sqlite3.connect(legacy) as raw:
        raw.execute(
            """
            CREATE TABLE accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                institution_id INTEGER NOT NULL,
                account_type TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'TWD',
                alias TEXT NOT NULL,
                masked_no TEXT NOT NULL,
                last_balance TEXT,
                last_synced_at TEXT,
                UNIQUE(institution_id, account_type, masked_no)
            )
            """
        )
        raw.execute("PRAGMA user_version = 0")

    called_backups: list[str] = []
    import core.db as core_db

    def _fake_backup(db_path: Path, *args: object, tag: str = "", **kwargs: object) -> Path:
        called_backups.append(tag)
        return db_path

    monkeypatch.setattr(core_db, "backup_database", _fake_backup)
    init_db(legacy)
    assert called_backups == [f"before_migrate_v{SCHEMA_VERSION}"]
    with get_connection(legacy) as conn:
        assert get_schema_version(conn) == SCHEMA_VERSION
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
        assert "account_key_hash" in cols

    # 3. 高於程式支援版本的 DB 應拋出 RuntimeError 避免降版損毀
    with get_connection(fresh) as conn:
        set_schema_version(conn, SCHEMA_VERSION + 1)
    with pytest.raises(RuntimeError, match="高於目前程式支援的版本"):
        init_db(fresh)


def test_v3_fk_constraints_and_per_account_bank_unique(tmp_path: Path) -> None:
    import sqlite3

    from core.migrations import SCHEMA_VERSION, get_schema_version

    db_path = tmp_path / "v3_constraints.db"
    init_db(db_path)

    with get_connection(db_path) as conn:
        assert get_schema_version(conn) == SCHEMA_VERSION
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # 已停用的舊表 category_rules 不應存在
        assert (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='category_rules'"
            ).fetchone()
            is None
        )

        # 兩個不同帳戶允許寫入相同純內容 dedup_hash，但同一帳戶內仍會去重
        acc1 = ensure_bank_account(
            conn,
            "700",
            "中華郵政（郵局）",
            "****11111",
            alias="帳戶一",
            account_key_hash=compute_account_key_hash("700", "000011111"),
        )
        acc2 = ensure_bank_account(
            conn,
            "700",
            "中華郵政（郵局）",
            "****22222",
            alias="帳戶二",
            account_key_hash=compute_account_key_hash("700", "000022222"),
        )
        sample = {
            "tx_date": "2026-12-26",
            "tx_datetime": "2026-12-26T10:00:00",
            "summary": "跨行轉入",
            "withdrawal": "0",
            "deposit": "100",
            "amount": "100",
            "balance_after": "100",
            "dedup_hash": "same-content-hash",
        }
        assert insert_bank_transactions(conn, acc1, [sample]) == (1, 0)
        assert insert_bank_transactions(conn, acc2, [sample]) == (1, 0)
        assert insert_bank_transactions(conn, acc1, [sample]) == (0, 1)

        # 部分唯一索引應阻擋同一機構/類型寫入重複的非空 account_key_hash
        inst_id = conn.execute("SELECT id FROM institutions WHERE code = '700'").fetchone()[0]
        dup_hash = compute_account_key_hash("700", "000011111")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO accounts (institution_id, account_type, currency, alias, masked_no, account_key_hash) "
                "VALUES (?, 'bank', 'TWD', '重複雜湊', '****99999', ?)",
                (inst_id, dup_hash),
            )

        # 孤兒 sync_log_id 應被外鍵阻擋
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO bank_transactions (account_id, tx_date, tx_datetime, dedup_hash, created_at, sync_log_id) "
                "VALUES (?, '2026-12-26', '2026-12-26T11:00:00', 'bad-fk-hash', '2026-12-26T11:00:00', 999999)",
                (acc1,),
            )
