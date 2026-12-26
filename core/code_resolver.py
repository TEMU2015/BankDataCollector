"""英數門市／站點代碼轉中文名稱對照模組（如 YouBike、麥當勞、客運站點、超商門市）。

使用方式：
1. 直接在下方字典填入對應的中文名稱；或
2. 建立 `data/code_map.json` 覆寫或擴充對照表（免改程式碼）。

範例 `data/code_map.json`：
{
  "YOUBIKE": {"5XF4": "台南成大光復校區"},
  "MCDONALDS": {"MOP-02": "麥當勞 行動點餐門市 02"}
}
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from core.normalizer import normalize_text

DEFAULT_CODE_MAP_PATH = Path("data") / "code_map.json"

# 預設為空字典；實際使用者站點／門市／公車對照統一儲存於 SQLite `code_aliases` 資料表
YOUBIKE_STATION_CODES: dict[str, str] = {}
MCDONALDS_STORE_CODES: dict[str, str] = {}
BUS_STOP_CODES: dict[str, str] = {}
CONVENIENCE_STORE_ABBRS: dict[str, str] = {}

CODE_TABLES: dict[str, dict[str, str]] = {
    "YOUBIKE": YOUBIKE_STATION_CODES,
    "MCDONALDS": MCDONALDS_STORE_CODES,
    "BUS": BUS_STOP_CODES,
    "CONVENIENCE": CONVENIENCE_STORE_ABBRS,
}


def load_code_overrides(
    override_path: str | Path | None = None,
    db_path: str | Path | None = None,
) -> dict[str, dict[str, str]]:
    """優先自 SQLite `code_aliases` 載入代碼對照表，若 DB 尚未初始化則回退至 `config/code_map.json`。"""
    merged = {ns: dict(table) for ns, table in CODE_TABLES.items()}
    try:
        from core.config_store import get_code_map_config

        json_tables = get_code_map_config(override_path) if override_path else get_code_map_config()
        for ns_key, mapping in json_tables.items():
            merged.setdefault(ns_key, {})
            for code, label in mapping.items():
                merged[ns_key][str(code).upper()] = str(label).strip()
    except Exception:
        pass

    try:
        from core.db import get_code_aliases_map, get_default_db_path

        target_db = Path(db_path) if db_path is not None else get_default_db_path()
        if target_db.exists():
            db_tables = get_code_aliases_map(target_db)
            for ns_key, mapping in db_tables.items():
                merged.setdefault(ns_key, {})
                for code, label in mapping.items():
                    merged[ns_key][str(code).upper()] = str(label).strip()
    except Exception:
        pass
    return merged


def resolve_merchant_code(
    description: str,
    code_tables: dict[str, dict[str, str]] | None = None,
) -> tuple[str, str | None]:
    """偵測並轉換明細中的英數門市／站點代碼。

    回傳 `(轉換後顯示名稱, 偵測到的代碼標籤或 None)`。
    代碼標籤格式如 `YOUBIKE:5XF4`、`MCDONALDS:MOP-02`，方便後續補齊對照表。
    """
    text = normalize_text(description)
    if not text:
        return "", None

    tables = code_tables if code_tables is not None else load_code_overrides()

    # 1. YouBike 2.0 / 2.0E 4 碼英數站點代碼
    yb_match = re.search(r"youbike.*?[-_]([a-z0-9]{4})\b", text, re.I)
    if yb_match:
        code = yb_match.group(1).upper()
        label = tables.get("YOUBIKE", {}).get(code, "")
        if label:
            return f"YouBike {label}", f"YOUBIKE:{code}"
        return text, f"YOUBIKE:{code}"

    # 2. 麥當勞 MOP / 門市代碼
    mc_match = re.search(r"麥當勞\s*(mop-\d+)", text, re.I)
    if mc_match:
        code = mc_match.group(1).upper()
        label = tables.get("MCDONALDS", {}).get(code, "")
        if label:
            return label, f"MCDONALDS:{code}"
        return text, f"MCDONALDS:{code}"

    # 3. 客運段次站點代碼（例如：統聯汽車客運股份有限公司-0034）
    bus_match = re.search(r"(統聯|和欣|國光|大都會|興南|欣欣|府城).*?[-_](\d{3,5})\b", text)
    if bus_match:
        carrier = bus_match.group(1)
        code = bus_match.group(2)
        label = tables.get("BUS", {}).get(code, "")
        if label:
            return f"{carrier}客運 {label}", f"BUS:{code}"
        return text, f"BUS:{code}"

    # 4. 統一超商簡稱展開
    if "統一超商" in text:
        for abbr, full_name in tables.get("CONVENIENCE", {}).items():
            if abbr in text and full_name:
                return full_name, f"CONVENIENCE:{abbr}"

    return text, None
