"""交通交易拆解（公司／路線站點）、商店據點拆分與連續進出站行程合併工具。

設計原則：
1. 完全不修改資料庫中的原始同步紀錄，只在查詢／顯示階段做結構化拆解與行程合併。
2. 支援手動連結（`manual_links`）與手動解除封鎖（`unlinked_pairs`），優先權高於自動配對。
3. YouBike 依縣市／營運區、車種（2.0／2.0E）與站點代碼拆解，並支援
   `data/youbike_aliases.json` 本機別名對照（格式：`{"台南市:5xEw": "站點名稱"}`）。
4. 一般商店或交通名稱若含 `-`（例如 `萊爾富便利商店-004440`、
   `一卡通票證股份有限公司-000001`、`台灣鐵路-台南站`），皆於第一個 `-` 切分為
   商店／公司 與 路線／據點。
5. 自動合併的連續行程配對（同一帳戶、12 小時內）：
   - `進站／上車` → `出站／下車`（同公司）
   - `進站` → `扣款`（同公司）
   - 台鐵連續兩筆 `0` 元 `扣款`
   - 連續兩筆 `0` 元 `段次扣款`（同公司）
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

DEFAULT_YOUBIKE_ALIASES_PATH = Path("data") / "youbike_aliases.json"

_TRANSIT_DOMAIN_HINTS = ("臺鐵", "台鐵", "高鐵", "捷運", "公車", "客運", "輕軌", "渡輪", "單車")
_TRANSIT_NAME_HINTS = (
    "台灣鐵路",
    "臺灣鐵路",
    "台鐵",
    "臺鐵",
    "高鐵",
    "捷運",
    "客運",
    "公車",
    "巨業交通",
    "YouBike",
    "微笑單車",
    "輕軌",
    "渡輪",
)
_TRA_OPERATOR_HINTS = ("台灣鐵路", "臺灣鐵路", "台鐵", "臺鐵")
_ENTRY_KEYWORDS = ("進站", "上車")
_EXIT_KEYWORDS = ("出站", "下車")
_MAX_TRIP_SECONDS = 12 * 3600


@dataclass(frozen=True)
class TransitInfo:
    """拆解後的商店／交通資訊。"""

    is_transit: bool
    operator: str = ""
    route_station: str = ""
    region: str = ""
    vehicle_type: str = ""
    station_code: str = ""
    station_alias: str = ""


def load_youbike_aliases(
    path: str | Path = DEFAULT_YOUBIKE_ALIASES_PATH,
    db_path: str | Path | None = None,
) -> dict[str, str]:
    """讀取 YouBike 代碼別名對照表（優先 SQLite `code_aliases`，相容舊版 `data/youbike_aliases.json`）。"""
    aliases: dict[str, str] = {}
    alias_path = Path(path)
    if alias_path.exists():
        try:
            raw = json.loads(alias_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    ck = str(k).strip()
                    cv = str(v).strip()
                    if ck and cv:
                        aliases[ck] = cv
                        aliases[ck.upper()] = cv
        except Exception:
            pass

    try:
        from core.code_resolver import load_code_overrides

        yb_table = load_code_overrides(db_path=db_path).get("YOUBIKE", {})
        for code, label in yb_table.items():
            c = str(code).strip()
            v = str(label).strip()
            if c and v:
                aliases[c] = v
                aliases[c.upper()] = v
    except Exception:
        pass
    return aliases


def parse_transit_info(
    place_text: str,
    tx_type: str = "",
    domain_name: str = "",
    youbike_aliases: dict[str, str] | None = None,
) -> TransitInfo:
    """將交易場所／商店名稱拆解為 (是否交通, 商店/公司, 路線/據點, YouBike 細項)。"""
    text = (place_text or "").strip()
    if not text:
        return TransitInfo(is_transit=False)

    aliases = youbike_aliases if youbike_aliases is not None else load_youbike_aliases()

    yb_a = re.match(
        r"^微笑單車YouBike_(.+?)\s*(2\.0E?)-(.+)$",
        text,
        re.IGNORECASE,
    )
    yb_b = re.match(
        r"^YouBike(2\.0E?)_(.+?)-(.+)$",
        text,
        re.IGNORECASE,
    )
    if yb_a or yb_b:
        if yb_a:
            region = yb_a.group(1).strip()
            vehicle_type = yb_a.group(2).strip().upper()
            station_code = yb_a.group(3).strip()
        else:
            vehicle_type = yb_b.group(1).strip().upper()
            region = yb_b.group(2).strip()
            station_code = yb_b.group(3).strip()

        alias = (
            aliases.get(f"{region}:{station_code}")
            or aliases.get(f"{region}:{station_code}".upper())
            or aliases.get(station_code)
            or aliases.get(station_code.upper())
            or ""
        )
        if alias:
            route_station = f"{vehicle_type} · {alias} ({station_code})"
        else:
            route_station = f"{vehicle_type} · {station_code}"

        return TransitInfo(
            is_transit=True,
            operator=f"YouBike ({region})",
            route_station=route_station,
            region=region,
            vehicle_type=vehicle_type,
            station_code=station_code,
            station_alias=alias,
        )

    # 台鐵餐旅／便當／商品等附屬商店並非鐵路交通行程
    tra_catering_match = re.match(r"^(?:台鐵|臺鐵)(餐旅|便當|商品|販賣|夢工場|餐廳)[-\s]*(.*)$", text)
    if tra_catering_match:
        kind = tra_catering_match.group(1)
        branch = tra_catering_match.group(2).strip()
        return TransitInfo(
            is_transit=False,
            operator=f"台鐵{kind}",
            route_station=branch,
        )

    is_transit = (
        any(k in text for k in _TRANSIT_NAME_HINTS)
        or any(k in domain_name for k in _TRANSIT_DOMAIN_HINTS)
        or any(k in tx_type for k in ("進站", "出站", "上車", "下車", "段次", "里程"))
    )

    if "-" in text:
        operator, route_station = text.split("-", 1)
        return TransitInfo(
            is_transit=is_transit,
            operator=operator.strip(),
            route_station=route_station.strip(),
        )

    mrt_match = re.match(r"^(?:台北|臺北)捷運\s*(.+?)(?:站)?$", text)
    if mrt_match:
        station = mrt_match.group(1).strip()
        return TransitInfo(
            is_transit=True,
            operator="台北捷運",
            route_station=station,
        )

    tra_match = re.match(
        r"^(?:台灣鐵路|臺灣鐵路|台鐵|臺鐵)(?!餐旅|便當|商品|販賣|夢工場|餐廳)\s*(.+?)(?:車站)?$",
        text,
    )
    if tra_match:
        station = tra_match.group(1).strip()
        return TransitInfo(
            is_transit=True,
            operator="台鐵",
            route_station=station,
        )

    if is_transit:
        return TransitInfo(is_transit=True, operator=text, route_station="")

    return TransitInfo(is_transit=False)


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.strip().replace("/", "-").replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(normalized, fmt)
        except ValueError:
            continue
    return None


def _format_duration(seconds: float) -> str:
    total_minutes = max(0, int(round(seconds / 60)))
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0 and minutes > 0:
        return f"{hours} 小時 {minutes} 分"
    if hours > 0:
        return f"{hours} 小時"
    if total_minutes == 0 and seconds > 0:
        return f"{int(round(seconds))} 秒"
    return f"{total_minutes} 分鐘"


def _is_entry(tx_type: str) -> bool:
    return any(k in (tx_type or "") for k in _ENTRY_KEYWORDS)


def _is_exit(tx_type: str) -> bool:
    return any(k in (tx_type or "") for k in _EXIT_KEYWORDS)


def _is_deduct(tx_type: str) -> bool:
    return "扣款" in (tx_type or "")


def _is_zero_amount(tx: dict[str, Any]) -> bool:
    try:
        return Decimal(str(tx.get("amount") or "0")) == 0
    except Exception:
        return False


def _is_tra_zero_deduct(tx: dict[str, Any]) -> bool:
    tx_type = str(tx.get("raw_tx_type") or tx.get("tx_type") or "")
    if not _is_deduct(tx_type) or not _is_zero_amount(tx):
        return False
    operator = str(tx.get("transit_operator") or "")
    domain = str(tx.get("domain_name") or "")
    return any(k in operator for k in _TRA_OPERATOR_HINTS) or any(
        k in domain for k in _TRA_OPERATOR_HINTS
    )


def _is_section_zero_deduct(tx: dict[str, Any]) -> bool:
    tx_type = str(tx.get("raw_tx_type") or tx.get("tx_type") or "")
    return "段次扣款" in tx_type and _is_zero_amount(tx)


def _same_operator(tx_a: dict[str, Any], tx_b: dict[str, Any]) -> bool:
    op_a = str(tx_a.get("transit_operator") or "")
    op_b = str(tx_b.get("transit_operator") or "")
    return not op_a or not op_b or op_a == op_b


def _within_trip_window(dt_a: datetime | None, dt_b: datetime | None) -> tuple[bool, float]:
    if dt_a is None or dt_b is None:
        return False, 0.0
    duration_sec = (dt_b - dt_a).total_seconds()
    return 0 <= duration_sec <= _MAX_TRIP_SECONDS, duration_sec


def _merge_pair(
    entry_tx: dict[str, Any],
    exit_tx: dict[str, Any],
    duration_sec: float,
    pair_label: str | None = None,
    is_manual_link: bool = False,
) -> dict[str, Any]:
    entry_amt = Decimal(str(entry_tx.get("amount") or "0"))
    exit_amt = Decimal(str(exit_tx.get("amount") or "0"))
    total_amt = entry_amt + exit_amt

    entry_station = (
        entry_tx.get("boarding_stop")
        or entry_tx.get("transit_route_station")
        or entry_tx.get("location")
        or ""
    )
    exit_station = (
        exit_tx.get("alighting_stop")
        or exit_tx.get("transit_route_station")
        or exit_tx.get("location")
        or ""
    )
    if entry_station and exit_station and entry_station != exit_station:
        route_station = f"{entry_station} → {exit_station}"
    else:
        route_station = exit_station or entry_station

    operator = exit_tx.get("transit_operator") or entry_tx.get("transit_operator") or ""
    entry_type = entry_tx.get("effective_tx_type") or entry_tx.get("tx_type") or "進站"
    exit_type = exit_tx.get("effective_tx_type") or exit_tx.get("tx_type") or "出站"

    merchant_display = exit_tx.get("effective_merchant") or (
        f"{operator} {route_station}".strip() if operator else exit_tx.get("merchant_name", "")
    )
    duration_text = _format_duration(max(0.0, duration_sec))

    raw_snapshots = []
    for item in (entry_tx, exit_tx):
        raw_snapshots.extend(item.get("raw_snapshots") or [])

    edit_history = []
    for item in (entry_tx, exit_tx):
        edit_history.extend(item.get("edit_history") or [])

    merged = dict(exit_tx)
    merged["tx_datetime"] = exit_tx["tx_datetime"]
    merged["amount"] = str(total_amt)
    merged["balance_after"] = exit_tx.get("balance_after")
    merged["effective_tx_type"] = (
        exit_tx.get("override_tx_type")
        or pair_label
        or f"{entry_type} → {exit_type}"
    )
    merged["effective_merchant"] = merchant_display
    merged["transit_operator"] = operator
    merged["transit_route_station"] = route_station
    merged["bus_route"] = exit_tx.get("bus_route") or entry_tx.get("bus_route") or ""
    merged["boarding_stop"] = entry_station
    merged["alighting_stop"] = exit_station
    merged["is_merged_trip"] = True
    merged["is_manual_link"] = is_manual_link
    merged["merged_raw_ids"] = [int(entry_tx["id"]), int(exit_tx["id"])]
    merged["trip_info"] = {
        "entry_tx_id": int(entry_tx["id"]),
        "exit_tx_id": int(exit_tx["id"]),
        "entry_time": entry_tx["tx_datetime"],
        "exit_time": exit_tx["tx_datetime"],
        "duration_minutes": int(round(max(0.0, duration_sec) / 60)),
        "duration_text": duration_text,
        "entry_station": entry_station,
        "exit_station": exit_station,
        "entry_tx_type": entry_type,
        "exit_tx_type": exit_type,
        "is_manual_link": is_manual_link,
    }
    merged["raw_snapshots"] = raw_snapshots
    merged["edit_history"] = edit_history
    merged["is_edited"] = bool(entry_tx.get("is_edited") or exit_tx.get("is_edited"))
    return merged


def merge_consecutive_trips(
    transactions: list[dict[str, Any]],
    manual_links: list[tuple[int, int]] | None = None,
    unlinked_pairs: set[tuple[int, int]] | None = None,
) -> list[dict[str, Any]]:
    """合併同一帳戶的行程（手動連結優先，並跳過使用者已解除的配對）。"""
    if not transactions:
        return []

    blocked = set(unlinked_pairs or ())
    tx_by_id = {int(tx["id"]): tx for tx in transactions}
    claimed_ids: set[int] = set()
    merged_all: list[dict[str, Any]] = []

    # 0) 優先套用使用者手動連結的行程
    for entry_id, exit_id in (manual_links or []):
        eid, xid = int(entry_id), int(exit_id)
        if eid == xid or eid in claimed_ids or xid in claimed_ids:
            continue
        if eid not in tx_by_id or xid not in tx_by_id:
            continue
        entry_tx, exit_tx = tx_by_id[eid], tx_by_id[xid]
        dt_a = _parse_iso_dt(entry_tx.get("tx_datetime"))
        dt_b = _parse_iso_dt(exit_tx.get("tx_datetime"))
        # 若使用者選反順序，自動以較早者為進站、較晚者為出站
        if dt_a and dt_b and dt_a > dt_b:
            entry_tx, exit_tx = exit_tx, entry_tx
            dt_a, dt_b = dt_b, dt_a
        dur = (dt_b - dt_a).total_seconds() if (dt_a and dt_b) else 0.0
        merged_all.append(
            _merge_pair(entry_tx, exit_tx, dur, is_manual_link=True)
        )
        claimed_ids.add(int(entry_tx["id"]))
        claimed_ids.add(int(exit_tx["id"]))

    remaining = [tx for tx in transactions if int(tx["id"]) not in claimed_ids]

    grouped: dict[int, list[dict[str, Any]]] = {}
    for tx in remaining:
        grouped.setdefault(int(tx["account_id"]), []).append(tx)

    def is_blocked(tx_a: dict[str, Any], tx_b: dict[str, Any]) -> bool:
        a, b = int(tx_a["id"]), int(tx_b["id"])
        return (a, b) in blocked or (b, a) in blocked

    for _acc_id, items in grouped.items():
        ordered = sorted(items, key=lambda r: (r.get("tx_datetime") or "", int(r.get("id") or 0)))
        pending_entry: dict[str, Any] | None = None
        pending_dt: datetime | None = None
        pending_kind: str = ""

        for tx in ordered:
            tx_type = str(tx.get("raw_tx_type") or tx.get("tx_type") or "")
            tx_dt = _parse_iso_dt(tx.get("tx_datetime"))
            curr_tra_zero = _is_tra_zero_deduct(tx)
            curr_section_zero = _is_section_zero_deduct(tx)

            if _is_entry(tx_type):
                if pending_entry is not None:
                    merged_all.append(pending_entry)
                pending_entry = tx
                pending_dt = tx_dt
                pending_kind = "entry"
                continue

            if (
                pending_entry is not None
                and pending_kind == "entry"
                and _is_deduct(tx_type)
                and not is_blocked(pending_entry, tx)
            ):
                dt_ok, duration_sec = _within_trip_window(pending_dt, tx_dt)
                if _same_operator(pending_entry, tx) and dt_ok:
                    merged_all.append(
                        _merge_pair(pending_entry, tx, duration_sec)
                    )
                    pending_entry = None
                    pending_dt = None
                    pending_kind = ""
                    continue

            if curr_section_zero:
                if (
                    pending_entry is not None
                    and pending_kind == "section_zero"
                    and not is_blocked(pending_entry, tx)
                ):
                    dt_ok, duration_sec = _within_trip_window(pending_dt, tx_dt)
                    if _same_operator(pending_entry, tx) and dt_ok:
                        merged_all.append(
                            _merge_pair(pending_entry, tx, duration_sec)
                        )
                        pending_entry = None
                        pending_dt = None
                        pending_kind = ""
                        continue
                    merged_all.append(pending_entry)
                elif pending_entry is not None:
                    merged_all.append(pending_entry)
                pending_entry = tx
                pending_dt = tx_dt
                pending_kind = "section_zero"
                continue

            if curr_tra_zero:
                if (
                    pending_entry is not None
                    and pending_kind == "tra_zero"
                    and not is_blocked(pending_entry, tx)
                ):
                    dt_ok, duration_sec = _within_trip_window(pending_dt, tx_dt)
                    if dt_ok:
                        merged_all.append(
                            _merge_pair(pending_entry, tx, duration_sec)
                        )
                        pending_entry = None
                        pending_dt = None
                        pending_kind = ""
                        continue
                    merged_all.append(pending_entry)
                elif pending_entry is not None:
                    merged_all.append(pending_entry)
                pending_entry = tx
                pending_dt = tx_dt
                pending_kind = "tra_zero"
                continue

            if (
                _is_exit(tx_type)
                and pending_entry is not None
                and pending_kind == "entry"
                and not is_blocked(pending_entry, tx)
            ):
                dt_ok, duration_sec = _within_trip_window(pending_dt, tx_dt)
                if _same_operator(pending_entry, tx) and dt_ok:
                    merged_all.append(_merge_pair(pending_entry, tx, duration_sec))
                    pending_entry = None
                    pending_dt = None
                    pending_kind = ""
                    continue

                merged_all.append(pending_entry)
                pending_entry = None
                pending_dt = None
                pending_kind = ""
                merged_all.append(tx)
                continue

            merged_all.append(tx)

        if pending_entry is not None:
            merged_all.append(pending_entry)

    return sorted(
        merged_all,
        key=lambda r: (r.get("tx_datetime") or "", int(r.get("id") or 0)),
        reverse=True,
    )
