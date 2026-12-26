"""資料庫覆寫（user_note）與全局別名（含郵局局號）隔離測試。"""

from pathlib import Path

from core.db import (
    get_connection,
    get_dashboard_data,
    init_db,
    resolve_bank_counterparty_alias,
    update_transaction_override,
)


def test_user_note_override_and_immutable_raw_row(tmp_path: Path) -> None:
    db_path = tmp_path / "test_collector.db"
    init_db(db_path)

    with get_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO institutions (code, name, inst_type) VALUES ('IPASS', '一卡通', 'e_ticket')"
        )
        inst_id = conn.execute("SELECT id FROM institutions WHERE code = 'IPASS'").fetchone()[0]
        conn.execute(
            "INSERT INTO accounts (institution_id, account_type, currency, alias, masked_no) VALUES (?, 'card', 'TWD', '測試卡', '****1234')",
            (inst_id,),
        )
        acc_id = conn.execute("SELECT id FROM accounts LIMIT 1").fetchone()[0]
        conn.execute(
            """
            INSERT INTO e_ticket_transactions (
                account_id, tx_datetime, tx_type, merchant_name, location,
                amount, balance_after, category, is_internal_transfer,
                raw_description, dedup_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                acc_id,
                "2026-12-20T10:00:00",
                "扣款",
                "統一超商",
                "統一超商-測試門市",
                "-45",
                "300",
                "飲食",
                0,
                "2026/12/20 10:00:00 | 扣款 | 統一超商-測試門市 | 小額消費",
                "hash_test_001",
                "2026-12-20T10:05:00",
            ),
        )
        tx_id = conn.execute("SELECT id FROM e_ticket_transactions LIMIT 1").fetchone()[0]

    update_transaction_override(
        db_path=db_path,
        tx_id=tx_id,
        structured_meta={"branch_name": "光復門市", "user_note": "訪友"},
    )

    dash = get_dashboard_data(db_path)
    tx_rows = dash["transactions"]
    assert len(tx_rows) == 1
    assert tx_rows[0]["branch_name"] == "光復門市"
    assert tx_rows[0]["user_note"] == "訪友"
    assert tx_rows[0]["is_edited"] is True
    # 原始交易列內容維持不變
    assert tx_rows[0]["raw_description"] == "2026/12/20 10:00:00 | 扣款 | 統一超商-測試門市 | 小額消費"
    assert len(tx_rows[0]["edit_history"]) == 2


def test_resolve_alias_supports_account_glob_and_branch_code() -> None:
    aliases = [
        {"id": 1, "bank_code": "007", "account_pattern": "10357****9751", "alias": "範例一銀"},
        {"id": 2, "bank_code": "700", "account_pattern": "003107", "alias": "成功大學郵局"},
    ]

    m1 = resolve_bank_counterparty_alias(aliases, "007", "10357029751")
    assert m1 is not None and m1["alias"] == "範例一銀"

    m2 = resolve_bank_counterparty_alias(aliases, "700", "003107")
    assert m2 is not None and m2["alias"] == "成功大學郵局"

    assert resolve_bank_counterparty_alias(aliases, "004", "003107") is None
