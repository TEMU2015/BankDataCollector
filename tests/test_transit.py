"""core.transit 拆解與連續行程合併測試（全匿名資料）。"""

from core.transit import merge_consecutive_trips, parse_transit_info


def test_parse_youbike_formats_with_alias() -> None:
    aliases = {"台南市:5xEw": "成功大學光復校區"}

    info_a = parse_transit_info("微笑單車YouBike_台南市 2.0E-5xEw", "扣款", "", aliases)
    assert info_a.is_transit is True
    assert info_a.operator == "YouBike (台南市)"
    assert info_a.vehicle_type == "2.0E"
    assert info_a.station_code == "5xEw"
    assert info_a.station_alias == "成功大學光復校區"
    assert info_a.route_station == "2.0E · 成功大學光復校區 (5xEw)"

    info_b = parse_transit_info("YouBike2.0_台南市-5xEw", "扣款", "", aliases)
    assert info_b.is_transit is True
    assert info_b.vehicle_type == "2.0"
    assert info_b.station_code == "5xEw"


def test_parse_tra_catering_excluded_from_transit() -> None:
    info = parse_transit_info("台鐵餐旅-高雄鐵路餐廳", "扣款")
    assert info.is_transit is False
    assert info.operator == "台鐵餐旅"
    assert info.route_station == "高雄鐵路餐廳"

    bento = parse_transit_info("台鐵便當 台北", "扣款")
    assert bento.is_transit is False


def test_parse_hyphen_mrt_and_tra() -> None:
    store = parse_transit_info("萊爾富便利商店-004440", "扣款")
    assert store.is_transit is False
    assert store.operator == "萊爾富便利商店"
    assert store.route_station == "004440"

    mrt = parse_transit_info("台北捷運 台北車站", "進站")
    assert mrt.is_transit is True
    assert mrt.operator == "台北捷運"
    assert mrt.route_station == "台北車" or mrt.route_station == "台北"

    tra = parse_transit_info("台鐵 善化車站", "出站")
    assert tra.is_transit is True
    assert tra.operator == "台鐵"
    assert tra.route_station == "善化"


def _mk_tx(
    tx_id: int,
    account_id: int,
    dt: str,
    tx_type: str,
    amount: str,
    operator: str,
    station: str,
    balance: str,
) -> dict:
    return {
        "id": tx_id,
        "account_id": account_id,
        "tx_datetime": dt,
        "tx_type": tx_type,
        "raw_tx_type": tx_type,
        "amount": amount,
        "balance_after": balance,
        "transit_operator": operator,
        "transit_route_station": station,
        "merchant_name": f"{operator}-{station}",
        "raw_snapshots": [{"id": tx_id}],
        "edit_history": [],
    }


def test_merge_entry_exit_and_blocklist() -> None:
    t1 = _mk_tx(1, 10, "2026-12-20T19:28:00", "進站", "0", "台鐵", "民雄站", "500")
    t2 = _mk_tx(2, 10, "2026-12-20T20:35:00", "出站", "-68", "台鐵", "善化站", "432")

    merged = merge_consecutive_trips([t1, t2])
    assert len(merged) == 1
    assert merged[0]["is_merged_trip"] is True
    assert merged[0]["amount"] == "-68"
    assert merged[0]["tx_datetime"] == "2026-12-20T20:35:00"
    assert merged[0]["trip_info"]["duration_text"] == "1 小時 7 分"

    # 雙向封鎖解除配對後不得再自動合併
    unmerged = merge_consecutive_trips([t1, t2], unlinked_pairs={(2, 1)})
    assert len(unmerged) == 2
    assert all(not row.get("is_merged_trip") for row in unmerged)


def test_merge_manual_link_auto_swaps_order() -> None:
    t1 = _mk_tx(10, 10, "2026-12-20T12:01:00", "進站", "0", "台鐵", "台南站", "300")
    t2 = _mk_tx(11, 10, "2026-12-20T12:09:00", "出站", "-15", "台鐵", "台南站", "285")

    merged = merge_consecutive_trips([t1, t2], manual_links=[(11, 10)])
    assert len(merged) == 1
    assert merged[0]["is_manual_link"] is True
    assert merged[0]["trip_info"]["entry_tx_id"] == 10
    assert merged[0]["trip_info"]["exit_tx_id"] == 11


def test_merge_respects_12h_window_and_tra_zero_deduct() -> None:
    t1 = _mk_tx(1, 10, "2026-12-20T08:00:00", "扣款", "0", "台灣鐵路", "台南站", "200")
    t2 = _mk_tx(2, 10, "2026-12-20T09:10:00", "扣款", "0", "台鐵", "嘉義站", "200")
    merged = merge_consecutive_trips([t1, t2])
    assert len(merged) == 1
    assert merged[0]["is_merged_trip"] is True

    # 超過 12 小時不應自動合併
    t3 = _mk_tx(3, 10, "2026-12-21T08:00:00", "扣款", "0", "台鐵", "台中站", "200")
    split = merge_consecutive_trips([t1, t3])
    assert len(split) == 2
