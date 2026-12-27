from decimal import Decimal

from crawlers.bank_103_skbank import (
    _parse_agent_bank,
    _split_note_and_account,
    _split_select_option_value,
    parse_skbank_datetime,
    parse_skbank_html_table,
    parse_skbank_rows,
)


def test_parse_skbank_datetime_gregorian_and_roc():
    assert parse_skbank_datetime("2026/12/27 14:30:05") == (
        "2026-12-27",
        "2026-12-27 14:30:05",
    )
    assert parse_skbank_datetime("115/12/27") == (
        "2026-12-27",
        "2026-12-27 00:00:00",
    )
    assert parse_skbank_datetime("115-05-09 9:15") == (
        "2026-05-09",
        "2026-05-09 09:15:00",
    )


def test_parse_helpers():
    assert _parse_agent_bank("0019") == ("0019", "103", "臺灣新光商業銀行")
    assert _parse_agent_bank("004 台灣銀行") == ("", "004", "臺灣銀行")
    assert _split_note_and_account("範例配息 / --\n9999000-01") == ("範例配息", "9999000-01")
    assert _split_note_and_account("範例轉帳 / 範例轉帳\n00000010000*****") == (
        "範例轉帳",
        "00000010000*****",
    )
    assert _split_note_and_account("0000000123456789 / --\n0000000123456789") == (
        "",
        "0000000123456789",
    )
    assert _split_note_and_account("0000000987654321 / 即時代發平台(紅包)\n0000000987654321") == (
        "即時代發平台(紅包)",
        "0000000987654321",
    )
    assert _split_note_and_account("自訂備註一 / 對方附言二\n0000000987654321") == (
        "自訂備註一 / 對方附言二",
        "0000000987654321",
    )
    assert _split_select_option_value("0000010000000001") == ("0000010000000001", "TWD")
    assert _split_select_option_value("0019000000002JPY") == ("0019000000002", "JPY")


def test_parse_skbank_empty_notification():
    html = '<div class="notification notification--error">MS05:讀不到符合條件的資料</div>'
    assert parse_skbank_html_table(html) == []


def test_parse_skbank_section_table_and_rows():
    html = """
    <table class="sectionTable forPrint">
      <thead>
        <tr>
          <th><div><span>序號</span></div></th>
          <th><div><span>交易日</span></div></th>
          <th><div><span>代理行</span></div></th>
          <th><div><span>摘要</span></div></th>
          <th><div><span>支出</span></div></th>
          <th><div><span>存入</span></div></th>
          <th><div><span>帳戶餘額</span></div></th>
          <th class="hidden"><div><span>摘要</span></div></th>
          <th><div><span>備註1 / 備註2<br>對方帳號</span></div></th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td data-th="序號"><div>1</div></td>
          <td data-th="交易日"><div>2026/09/14<br>00:43:51</div></td>
          <td data-th="代理行"><div>0019</div></td>
          <td data-th="摘要"><div>基金配息</div></td>
          <td class="alignRight" data-th="支出"><div>0</div></td>
          <td class="alignRight" data-th="存入"><div>10</div></td>
          <td class="alignRight" data-th="帳戶餘額"><div>10</div></td>
          <td class="hidden" data-th="摘要"><div>基金配息</div></td>
          <td data-th="備註1 / 備註2 對方帳號"><div>範例配息 / --<br>9999000-01</div></td>
        </tr>
        <tr>
          <td data-th="序號"><div>2</div></td>
          <td data-th="交易日"><div>2026/09/14<br>10:23:09</div></td>
          <td data-th="代理行"><div>004 台灣銀行</div></td>
          <td data-th="摘要"><div>網銀跨支</div></td>
          <td class="alignRight" data-th="支出"><div>10</div></td>
          <td class="alignRight" data-th="存入"><div>0</div></td>
          <td class="alignRight" data-th="帳戶餘額"><div>0</div></td>
          <td class="hidden" data-th="摘要"><div>網銀跨支</div></td>
          <td data-th="備註1 / 備註2 對方帳號"><div>範例轉出 / 範例轉出<br>00000010000*****</div></td>
        </tr>
      </tbody>
    </table>
    """
    raw_rows = parse_skbank_html_table(html)
    assert len(raw_rows) == 2

    parsed, latest_balance = parse_skbank_rows(raw_rows, "0000010000000001")
    assert latest_balance == Decimal("0")
    assert len(parsed) == 2

    tx0 = parsed[0]
    assert tx0["tx_date"] == "2026-09-14"
    assert tx0["tx_datetime"] == "2026-09-14 00:43:51"
    assert tx0["branch_code"] == "0019"
    assert tx0["counterparty_bank_code"] == ""
    assert tx0["counterparty_bank_name"] == ""
    assert tx0["deposit"] == "10"
    assert tx0["amount"] == "10"
    assert tx0["remark"] == "範例配息"
    assert tx0["counterparty_account"] == "9999000-01"

    tx1 = parsed[1]
    assert tx1["tx_datetime"] == "2026-09-14 10:23:09"
    assert tx1["counterparty_bank_code"] == "004"
    assert tx1["counterparty_bank_name"] == "臺灣銀行"
    assert tx1["withdrawal"] == "10"
    assert tx1["amount"] == "-10"
    assert tx1["remark"] == "範例轉出"
    assert tx1["counterparty_account"] == "00000010000*****"
