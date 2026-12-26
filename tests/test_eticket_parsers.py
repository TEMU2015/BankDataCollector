"""一卡通（iPASS）與悠遊卡（EasyCard）解析規則測試（全匿名資料）。"""

from decimal import Decimal

import pytest

pytest.importorskip("selenium")

from crawlers.easycard_crawler import EasyCardCrawler
from crawlers.ipass_crawler import IPassCrawler


def test_ipass_convert_raw_rows_sign_dedup_and_format() -> None:
    crawler = IPassCrawler(driver=None, card_no="000000001234")  # type: ignore[arg-type]
    raw_rows = [
        [
            "101",
            "2026/12/18 08:00:00",
            "加值",
            "便利商店-測試店",
            "+100",
            "500",
            "0",
            "0",
            "01",
            "小額消費",
            "加值",
            "100",
            "[]",
        ],
        [
            "102",
            "2026/12/18 08:15:00",
            "扣款",
            "台灣鐵路-台南站",
            "-20",
            "480",
            "0",
            "0",
            "02",
            "臺鐵",
            "扣款",
            "20",
            "",
        ],
        # 同秒重複扣款應透過 occ_key 產生不同 dedup_hash
        [
            "103",
            "2026/12/18 08:15:00",
            "扣款",
            "台灣鐵路-台南站",
            "-20",
            "480",
            "0",
            "0",
            "02",
            "臺鐵",
            "扣款",
            "20",
            "",
        ],
    ]

    records, latest_balance, _ = crawler.convert_raw_rows(raw_rows)
    assert len(records) == 3
    assert latest_balance == Decimal("500")
    assert records[0].amount == Decimal("100")
    assert records[1].amount == Decimal("-20")
    assert records[1].raw_description == "2026/12/18 08:15:00 | 扣款 | 台灣鐵路-台南站 | 臺鐵"
    assert records[1].dedup_hash != records[2].dedup_hash


def test_easycard_convert_raw_rows_bus_route_and_sign() -> None:
    crawler = EasyCardCrawler(driver=None, card_no="000000005678")  # type: ignore[arg-type]
    raw_rows = [
        [
            "2026/12/19 09:00:00",
            "自動加值",
            "超商門市",
            "500",
            "620",
            "0",
            "0",
            "1",
            "500",
            "統一超商",
        ],
        [
            "2026/12/19 09:30:00",
            "扣款",
            "2路",
            "18",
            "602",
            "0",
            "0",
            "2",
            "518",
            "範例客運-2路",
        ],
    ]

    records, latest_balance, _ = crawler.convert_raw_rows(raw_rows)
    assert len(records) == 2
    assert latest_balance == Decimal("620")
    assert records[0].amount == Decimal("500")
    assert records[1].amount == Decimal("-18")
    assert records[1].extra.get("transit_operator") == "範例客運"
    assert records[1].extra.get("bus_route") == "2路"
    assert records[1].raw_description == "2026/12/19 09:30:00 | 扣款 | 2路 | 範例客運-2路"
