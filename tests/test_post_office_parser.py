"""中華郵政（700）v3 明細解析規則測試（全匿名資料）。"""

from decimal import Decimal

import pytest

pytest.importorskip("selenium")

from crawlers.bank_700_post_office import parse_post_office_rows


def test_post_office_v3_rules_anonymized() -> None:
    raw_rows = [
        # 表頭列（應跳過）
        ["交易日期\n交易時間", "摘要", "沖銷記號", "提款金額", "存款金額", "結存金額", "備註", "附言"],
        # 1. 手續費 0 元列 + 主交易（機器碼格式 A）
        ["115/12/21\n13:33:15", "手續費　", "", "0", "", "475", "004-700-TEST72D9\n臺灣銀行", ""],
        ["115/12/21\n13:33:15", "網路跨行", "", "100", "", "475", "0000003008000001", "測試備註"],
        # 2. 利息（OF-XXXXXX）
        ["115/12/21\n03:25:43", "利　　息", "", "", "2", "477", "OF-900000", ""],
        # 3. 續上一筆 + 主交易（混合帳號與戶名）
        ["115/12/20\n21:19:10", "續上一筆", "", "", "0", "475", "", "續行測試"],
        ["115/12/20\n21:19:10", "網路轉帳", "", "", "170", "475", "0101*****99999\n王＊明", ""],
        # 4. 郵務支付（前 6 碼僅寫 branch_code）
        ["115/12/04\n11:12:36", "郵務支付", "", "196", "", "169", "003107票品", ""],
        # 5. 全形轉半形
        ["115/11/10\n09:58:39", "網路轉帳", "", "500", "", "412", "00214110000001", "ＭＳ３６５續約"],
        # 6. 電子支付（代碼寫入 tx_seq，不寫入 counterparty_account）
        ["115/11/30\n16:28:01", "手續費　", "", "0", "", "365", "電支儲值　", ""],
        ["115/11/30\n16:28:01", "一卡通　", "", "100", "", "365", "0063340000001", ""],
    ]

    records, latest_balance = parse_post_office_rows(raw_rows, account_id=1, sort_order="DESC")
    assert latest_balance == Decimal("475")
    # 0 元手續費列與續上一筆列應合併，剩下 6 筆主交易
    assert len(records) == 6

    by_dt = {r["tx_datetime"]: r for r in records}

    # 機器碼解析
    cross = by_dt["2026-12-21 13:33:15"]
    assert cross["fee"] == "0"
    assert cross["machine_id"] == "TEST72D9"
    assert cross["machine_bank_code"] == "700"

    # 利息 OF-900000
    interest = by_dt["2026-12-21 03:25:43"]
    assert interest["counterparty_account"] == "OF-900000"
    assert interest["branch_code"] == "900000"

    # 續上一筆合併 + 混合帳號與戶名
    cont = by_dt["2026-12-20 21:19:10"]
    assert "續行測試" in cont["memo"]
    assert "續上一筆" not in cont["memo"]
    assert cont["counterparty_account"] == "000101*****99999"
    assert cont["counterparty_name"] == "王*明"

    # 郵務支付
    postal = by_dt["2026-12-04 11:12:36"]
    assert postal["branch_code"] == "003107"
    assert postal["counterparty_account"] == ""
    assert "票品" in postal["remark"]

    # 全形轉半形
    fw = by_dt["2026-11-10 09:58:39"]
    assert "MS365" in fw["memo"]

    # 電子支付
    epay = by_dt["2026-11-30 16:28:01"]
    assert epay["counterparty_account"] == ""
    assert epay["tx_seq"] == "0063340000001"
    assert "電支儲值" in epay["remark"]
