"""確定性測試假資料（Seed Fixtures）：完全不含真實個資，覆蓋電子票證、中華郵政 v3、永豐金證券與舊版相容批次。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from core.db import (
    TEST_DB_PATH,
    ensure_bank_account,
    ensure_easycard_account,
    ensure_ipass_account,
    ensure_securities_account,
    get_connection,
    init_db,
    insert_bank_transactions,
    insert_e_ticket_transactions,
    insert_securities_profit_loss,
    insert_securities_trades,
    is_test_db_path,
    log_sync,
    update_sync_log,
    upsert_bank_counterparty_alias,
    upsert_securities_positions,
    upsert_securities_settlements,
    upsert_stock_names,
)
from core.normalizer import TransactionRecord


def _parse_post_office_rows_offline(raw_rows: list[list[str]], account_id: int) -> tuple[list[dict[str, Any]], Decimal | None]:
    """優先使用正式 `crawlers.bank_700_post_office.parse_post_office_rows`；若無 selenium 則降級提示。"""
    from crawlers.bank_700_post_office import parse_post_office_rows

    return parse_post_office_rows(raw_rows, account_id, sort_order="DESC")


def seed_test_database(db_path: str | Path = TEST_DB_PATH) -> dict[str, int]:
    """將確定性假資料寫入測試資料庫（僅允許測試檔名，避免誤寫正式 DB）。"""
    target = Path(db_path)
    if not is_test_db_path(target):
        raise ValueError(f"安全防護：拒絕將測試假資料寫入非測試資料庫（{target}）。")

    init_db(target)
    summary: dict[str, int] = {}

    with get_connection(target) as conn:
        # 1. 電子票證（悠遊卡 + 一卡通），分 2 批同步方便測試 delete_sync
        easy_acc = ensure_easycard_account(conn, "1234", alias="測試悠遊卡 (1234)")
        ipass_acc = ensure_ipass_account(conn, "5678", alias="測試一卡通 (5678)")

        et_log_1 = log_sync(conn, easy_acc, "悠遊卡", "running", message="Seed 舊批次")
        et_old_records = [
            TransactionRecord(
                account_key="easycard:1234",
                tx_datetime="2026-12-01 08:15:00",
                tx_type="扣款",
                amount=Decimal("-15"),
                balance_after=Decimal("485"),
                raw_description="大台南公車 紅幹線 進站",
                merchant_name="大台南公車",
                location="台南火車站",
                dedup_hash="seed:et:old:1",
            ),
            TransactionRecord(
                account_key="easycard:1234",
                tx_datetime="2026-12-01 08:42:00",
                tx_type="扣款",
                amount=Decimal("-11"),
                balance_after=Decimal("474"),
                raw_description="大台南公車 紅幹線 出站",
                merchant_name="大台南公車",
                location="成大醫院",
                dedup_hash="seed:et:old:2",
            ),
            TransactionRecord(
                account_key="easycard:1234",
                tx_datetime="2026-12-02 12:10:00",
                tx_type="扣款",
                amount=Decimal("-95"),
                balance_after=Decimal("379"),
                raw_description="測試便利商店 台南東區門市",
                merchant_name="測試便利商店",
                location="台南市東區",
                dedup_hash="seed:et:old:3",
            ),
        ]
        ins1, skp1 = insert_e_ticket_transactions(
            conn, easy_acc, et_old_records, latest_balance=Decimal("379"), sync_log_id=et_log_1
        )
        update_sync_log(conn, et_log_1, status="success", inserted_count=ins1, skipped_count=skp1, message="Seed 電子票證舊批次")

        et_log_2 = log_sync(conn, easy_acc, "悠遊卡", "running", message="Seed 新批次")
        et_new_records = [
            TransactionRecord(
                account_key="easycard:1234",
                tx_datetime="2026-12-20 18:30:00",
                tx_type="加值",
                amount=Decimal("500"),
                balance_after=Decimal("879"),
                raw_description="捷運車站現金加值",
                merchant_name="自動加值",
                location="高雄左營站",
                dedup_hash="seed:et:new:1",
            ),
            TransactionRecord(
                account_key="easycard:1234",
                tx_datetime="2026-12-20 19:05:00",
                tx_type="扣款",
                amount=Decimal("-120"),
                balance_after=Decimal("759"),
                raw_description="測試咖啡店 拿鐵",
                merchant_name="測試咖啡店",
                location="台南市",
                dedup_hash="seed:et:new:2",
            ),
        ]
        ins2, skp2 = insert_e_ticket_transactions(
            conn, easy_acc, et_new_records, latest_balance=Decimal("759"), sync_log_id=et_log_2
        )
        update_sync_log(conn, et_log_2, status="success", inserted_count=ins2, skipped_count=skp2, message="Seed 電子票證新批次")

        ip_log = log_sync(conn, ipass_acc, "一卡通", "running", message="Seed 一卡通批次")
        ip_ins, ip_skp = insert_e_ticket_transactions(
            conn,
            ipass_acc,
            [
                TransactionRecord(
                    account_key="ipass:5678",
                    tx_datetime="2026-12-18 09:10:00",
                    tx_type="扣款",
                    amount=Decimal("-20"),
                    balance_after=Decimal("280"),
                    raw_description="YouBike 台南",
                    merchant_name="YouBike",
                    location="成功大學",
                    dedup_hash="seed:ip:1",
                )
            ],
            latest_balance=Decimal("280"),
            sync_log_id=ip_log,
        )
        update_sync_log(conn, ip_log, status="success", inserted_count=ip_ins, skipped_count=ip_skp, message="Seed 一卡通")

        # 補上 1 組 trip_links、overrides 與 edit_history（供測試 delete_sync 清理關聯子表）
        e1_row = conn.execute("SELECT id FROM e_ticket_transactions WHERE dedup_hash='seed:et:old:1'").fetchone()
        e2_row = conn.execute("SELECT id FROM e_ticket_transactions WHERE dedup_hash='seed:et:old:2'").fetchone()
        n2_row = conn.execute("SELECT id FROM e_ticket_transactions WHERE dedup_hash='seed:et:new:2'").fetchone()
        if e1_row and e2_row:
            conn.execute(
                "INSERT OR IGNORE INTO trip_links (entry_tx_id, exit_tx_id, link_type, created_at) VALUES (?, ?, 'manual', '2026-12-01T09:00:00')",
                (int(e1_row[0]), int(e2_row[0])),
            )
        if n2_row:
            conn.execute(
                "INSERT OR REPLACE INTO transaction_overrides (tx_id, category, summary, updated_at) VALUES (?, '餐飲', '測試手動覆寫', '2026-12-20T19:10:00')",
                (int(n2_row[0]),),
            )
            conn.execute(
                "INSERT INTO transaction_edit_history (tx_id, field_name, old_value, new_value, edited_at) VALUES (?, 'category', '尚未分類', '餐飲', '2026-12-20T19:10:00')",
                (int(n2_row[0]),),
            )
        summary["e_ticket_transactions"] = ins1 + ins2 + ip_ins

        # 2. 中華郵政（700）v3 假資料（直接透過 parse_post_office_rows 解析）
        post_acc = ensure_bank_account(conn, "700", "中華郵政（郵局）", "****9999", alias="測試郵局 (****9999)")
        other_bank_acc = ensure_bank_account(conn, "007", "第一銀行", "****8888", alias="測試一銀 (****8888)")

        post_old_raw = [
            ["115/11/10\n09:58:39", "網路轉帳", "", "500", "0", "1200", "00214110999999", "ＭＳ３６５合購續約"],
            ["115/11/01\n13:42:58", "手續費　", "", "0", "0", "1700", "ＤＥＰＳＴ", ""],
            ["115/11/01\n13:42:58", "悠遊付", "", "100", "0", "1700", "0261101999999", ""],
            ["115/10/18\n16:43:03", "網路轉帳", "", "0", "399", "1800", "0101*****99999       張＊華", ""],
            ["115/10/12\n11:01:54", "郵務支付", "", "98", "0", "1401", "003100票品", ""],
            ["115/08/05\n14:52:33", "續上一筆", "", "", "", "", "退款", ""],
            ["115/08/05\n14:52:33", "無摺存款", "", "0", "500", "1499", "測試押金", ""],
            ["115/07/16\n14:54:49", "卡片提款", "", "1000", "0", "999", "OF-003100", ""],
        ]
        post_new_raw = [
            ["115/12/21\n13:33:15", "手續費　", "", "0", "0", "1173", "004-700-TBMT34D8", ""],
            ["115/12/21\n13:33:15", "網路跨行", "", "2", "0", "1173", "004臺灣銀行\n0000000000009999", "測試跨行轉出"],
            ["115/12/21\n03:25:43", "利　　息", "", "0", "2", "1175", "OF-900000", ""],
            ["115/12/06\n19:04:36", "手續費　", "", "0", "0", "1173", "007007-00799999", ""],
            ["115/12/06\n19:04:36", "跨行轉入", "", "0", "500", "1173", "007第一銀行\n0000000000008888", "測試一銀轉入"],
            ["115/12/06\n13:33:26", "手續費　", "", "0", "0", "673", "電支消費", ""],
            ["115/12/06\n13:33:26", "愛金卡", "", "30", "0", "673", "0261206999999", ""],
            ["115/12/04\n11:12:36", "郵務支付", "", "196", "0", "703", "003107票品", ""],
            ["115/11/30\n16:28:01", "手續費　", "", "0", "0", "899", "電支儲值", ""],
            ["115/11/30\n16:28:01", "一卡通", "", "100", "0", "899", "0063349999999", ""],
            ["115/11/30\n16:19:27", "手續費　", "", "0", "0", "999", "電支轉入", ""],
            ["115/11/30\n16:19:27", "全盈支付", "", "0", "500", "999", "0261130999999", ""],
        ]

        bk_log_1 = log_sync(conn, post_acc, "中華郵政（郵局）", "running", message="Seed 郵局舊批次")
        old_parsed, _ = _parse_post_office_rows_offline(post_old_raw, post_acc)
        bi1, bs1 = insert_bank_transactions(conn, post_acc, old_parsed, sync_log_id=bk_log_1)
        update_sync_log(conn, bk_log_1, status="success", inserted_count=bi1, skipped_count=bs1, message="Seed 郵局舊批次（8 筆範例）")

        bk_log_2 = log_sync(conn, post_acc, "中華郵政（郵局）", "running", message="Seed 郵局新批次")
        new_parsed, latest_bal = _parse_post_office_rows_offline(post_new_raw, post_acc)
        bi2, bs2 = insert_bank_transactions(conn, post_acc, new_parsed, latest_balance=latest_bal, sync_log_id=bk_log_2)
        update_sync_log(conn, bk_log_2, status="success", inserted_count=bi2, skipped_count=bs2, message="Seed 郵局新批次（7 筆範例）")

        # 模擬一筆舊版無 sync_log_id 的歷史紀錄（供測試舊時間窗備援刪除）
        legacy_ts = "2026-10-01T12:00:00"
        conn.execute(
            """
            INSERT OR IGNORE INTO bank_transactions (
                account_id, tx_date, tx_datetime, summary, withdrawal, deposit, amount,
                balance_after, remark, dedup_hash, created_at, sync_log_id
            ) VALUES (?, '2026-10-01', '2026-10-01 11:55:00', '郵務支付', '50', '0', '-50', '1000', '舊時間窗外紀錄', 'seed:bk:legacy:out', '2026-10-01T11:55:00', NULL)
            """,
            (post_acc,),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO bank_transactions (
                account_id, tx_date, tx_datetime, summary, withdrawal, deposit, amount,
                balance_after, remark, dedup_hash, created_at, sync_log_id
            ) VALUES (?, '2026-10-01', '2026-10-01 12:00:01', '郵務支付', '60', '0', '-60', '940', '舊時間窗內目標紀錄', 'seed:bk:legacy:target', '2026-10-01T12:00:01', NULL)
            """,
            (post_acc,),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO bank_transactions (
                account_id, tx_date, tx_datetime, summary, withdrawal, deposit, amount,
                balance_after, remark, dedup_hash, created_at, sync_log_id
            ) VALUES (?, '2026-10-01', '2026-10-01 12:00:00', '跨行轉入', '0', '100', '100', '5000', '他行同時段紀錄', 'seed:bk:legacy:other', ?, NULL)
            """,
            (other_bank_acc, legacy_ts),
        )
        conn.execute(
            """
            INSERT INTO sync_logs (account_id, institution_name, status, inserted_count, skipped_count, message, synced_at)
            VALUES (?, '中華郵政（郵局）', 'success', 1, 0, 'Seed 模擬舊版無 sync_log_id 同步', ?)
            """,
            (post_acc, legacy_ts),
        )
        summary["bank_transactions"] = bi1 + bi2 + 3

        # 全局對方戶名模糊比對範例規則
        conn.execute(
            """
            INSERT OR IGNORE INTO bank_counterparty_aliases (bank_code, account_pattern, alias, note, updated_at)
            VALUES ('700', '0101*99999', '張＊華（Seed測試）', '測試 * 模糊比對', '2026-12-21T12:00:00')
            """
        )

        # 3. 永豐金證券（9A00），含股票名稱、持股、交割款、成交與已實現損益
        sec_acc = ensure_securities_account(conn, "9A00", "永豐金證券", "****7777", alias="測試永豐證券 (****7777)")
        upsert_stock_names(conn, {"0050": "元大台灣50", "2330": "台積電", "00878": "國泰永續高股息"})

        sec_log_1 = log_sync(conn, sec_acc, "永豐金證券", "running", message="Seed 證券舊批次")
        st1, sts1 = insert_securities_trades(
            conn,
            sec_acc,
            [
                {
                    "trade_date": "2026-12-01",
                    "trade_datetime": "2026-12-01 09:05:12",
                    "code": "0050",
                    "action": "Buy",
                    "quantity_shares": 100,
                    "price": "190.5",
                    "amount": "19050",
                    "order_no": "S001",
                    "deal_seq": "1",
                    "dedup_hash": "seed:sec:tr:old:1",
                }
            ],
            sync_log_id=sec_log_1,
        )
        sp1, sps1 = insert_securities_profit_loss(
            conn,
            sec_acc,
            [
                {
                    "trade_date": "2026-12-01",
                    "code": "00878",
                    "quantity": 1000,
                    "price": "22.5",
                    "pnl": "1200",
                    "pr_ratio": "5.6",
                    "fee": "32",
                    "tax": "67",
                    "cost": "21300",
                    "dedup_hash": "seed:sec:pl:old:1",
                }
            ],
            sync_log_id=sec_log_1,
        )
        update_sync_log(conn, sec_log_1, status="success", inserted_count=st1 + sp1, skipped_count=sts1 + sps1, message="Seed 證券舊批次")

        sec_log_2 = log_sync(conn, sec_acc, "永豐金證券", "running", message="Seed 證券新批次")
        pos_cnt = upsert_securities_positions(
            conn,
            sec_acc,
            [
                {"code": "0050", "direction": "Buy", "quantity_shares": 100, "avg_price": "190.5", "last_price": "195.0", "pnl": "450"},
                {"code": "2330", "direction": "Buy", "quantity_shares": 10, "avg_price": "1020.0", "last_price": "1050.0", "pnl": "300"},
            ],
            sync_log_id=sec_log_2,
        )
        settle_cnt = upsert_securities_settlements(
            conn,
            sec_acc,
            [
                {"settle_day": "2026-12-21", "amount": "0", "slot": "T+0"},
                {"settle_day": "2026-12-22", "amount": "-10500", "slot": "T+1"},
                {"settle_day": "2026-12-23", "amount": "0", "slot": "T+2"},
            ],
            sync_log_id=sec_log_2,
        )
        st2, sts2 = insert_securities_trades(
            conn,
            sec_acc,
            [
                {
                    "trade_date": "2026-12-20",
                    "trade_datetime": "2026-12-20 10:12:30",
                    "code": "2330",
                    "action": "Buy",
                    "quantity_shares": 10,
                    "price": "1050.0",
                    "amount": "10500",
                    "order_no": "S002",
                    "deal_seq": "1",
                    "dedup_hash": "seed:sec:tr:new:1",
                }
            ],
            sync_log_id=sec_log_2,
        )
        sp2, sps2 = insert_securities_profit_loss(
            conn,
            sec_acc,
            [
                {
                    "trade_date": "2026-12-20",
                    "code": "0050",
                    "quantity": 50,
                    "price": "195.0",
                    "pnl": "225",
                    "pr_ratio": "2.4",
                    "fee": "14",
                    "tax": "29",
                    "cost": "9525",
                    "dedup_hash": "seed:sec:pl:new:1",
                }
            ],
            sync_log_id=sec_log_2,
        )
        update_sync_log(conn, sec_log_2, status="success", inserted_count=st2 + sp2, skipped_count=sts2 + sps2, message=f"Seed 證券新批次（持股 {pos_cnt} / 交割 {settle_cnt}）")
        summary["securities_positions"] = pos_cnt
        summary["securities_settlements"] = settle_cnt
        summary["securities_trades"] = st1 + st2
        summary["securities_profit_loss"] = sp1 + sp2

    return summary
