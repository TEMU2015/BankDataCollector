"""集中管理初始種子（seed）JSON 設定檔（銀行、消費分類與規則、商家／YouBike 代碼）。

`config/*.json` 作為 Git 版控的唯讀初始預設值；執行期的使用者自訂命名、代碼對照與分類群組
已統一儲存於 SQLite（`code_aliases`、`bank_counterparty_aliases`、`categories`），
備份時只需備份單一資料庫檔案。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"

BANKS_CONFIG_PATH = CONFIG_DIR / "banks.json"
BANKS_OVERRIDE_PATH = DATA_DIR / "banks_override.json"

CATEGORIES_CONFIG_PATH = CONFIG_DIR / "categories.json"
CATEGORIES_OVERRIDE_PATH = DATA_DIR / "categories_override.json"

CODE_MAP_CONFIG_PATH = CONFIG_DIR / "code_map.json"
CODE_MAP_OVERRIDE_PATH = DATA_DIR / "code_map.json"

EPAYMENTS_CONFIG_PATH = CONFIG_DIR / "e_payments.json"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def get_banks_config() -> dict[str, Any]:
    """回傳合併後的銀行代碼、全稱、簡稱與常見帳號長度設定。"""
    base = _read_json(BANKS_CONFIG_PATH)
    override = _read_json(BANKS_OVERRIDE_PATH)
    banks_by_code: dict[str, dict[str, Any]] = {}
    for item in base.get("banks", []) if isinstance(base.get("banks"), list) else []:
        if isinstance(item, dict) and item.get("code"):
            banks_by_code[str(item["code"]).strip()] = dict(item)
    for item in override.get("banks", []) if isinstance(override.get("banks"), list) else []:
        if isinstance(item, dict) and item.get("code"):
            code = str(item["code"]).strip()
            banks_by_code.setdefault(code, {}).update(item)

    short_names: dict[str, str] = {}
    for src in (base.get("institution_short_names"), override.get("institution_short_names")):
        if isinstance(src, dict):
            for k, v in src.items():
                short_names[str(k)] = str(v)

    banks_list = sorted(banks_by_code.values(), key=lambda x: str(x.get("code", "")))
    return {
        "banks": banks_list,
        "institution_short_names": short_names,
    }


def get_categories_config() -> dict[str, Any]:
    """回傳合併後的消費分類（支出／收入／帳戶互轉）與關鍵字規則設定。"""
    base = _read_json(CATEGORIES_CONFIG_PATH)
    override = _read_json(CATEGORIES_OVERRIDE_PATH)
    merged = dict(base)
    if override.get("uncategorized"):
        merged["uncategorized"] = str(override["uncategorized"])
    if isinstance(override.get("groups"), dict):
        groups = {k: list(v) for k, v in (base.get("groups") or {}).items() if isinstance(v, list)}
        for k, v in override["groups"].items():
            if isinstance(v, list):
                groups[k] = list(v)
        merged["groups"] = groups
    if isinstance(override.get("merchant_rules"), list):
        merged["merchant_rules"] = list(base.get("merchant_rules") or []) + list(override["merchant_rules"])
    return merged


def get_code_map_config(override_path: str | Path = CODE_MAP_OVERRIDE_PATH) -> dict[str, dict[str, str]]:
    """回傳合併 `config/code_map.json` 與 `data/code_map.json` 後的代碼對照表。"""
    merged: dict[str, dict[str, str]] = {}
    for path in (CODE_MAP_CONFIG_PATH, Path(override_path)):
        raw = _read_json(path)
        for ns, mapping in raw.items():
            ns_key = str(ns).upper().strip()
            if isinstance(mapping, dict):
                merged.setdefault(ns_key, {})
                for code, label in mapping.items():
                    merged[ns_key][str(code).upper().strip()] = str(label).strip()
    return merged


def save_code_map_entry(
    namespace: str,
    code: str,
    label: str,
    *,
    override_path: str | Path = CODE_MAP_OVERRIDE_PATH,
) -> dict[str, dict[str, str]]:
    """寫入單筆代碼對照至 `data/code_map.json`（免改程式碼，方便備份）。"""
    ns_key = str(namespace).upper().strip()
    code_key = str(code).upper().strip()
    if not ns_key or not code_key:
        raise ValueError("代碼類型與代碼皆不可為空。")
    path = Path(override_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = _read_json(path)
    raw.setdefault(ns_key, {})
    if not isinstance(raw[ns_key], dict):
        raw[ns_key] = {}
    raw[ns_key][code_key] = str(label).strip()
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return get_code_map_config(path)


def delete_code_map_entry(
    namespace: str,
    code: str,
    *,
    override_path: str | Path = CODE_MAP_OVERRIDE_PATH,
) -> dict[str, dict[str, str]]:
    """從 `data/code_map.json` 刪除單筆代碼對照。"""
    ns_key = str(namespace).upper().strip()
    code_key = str(code).upper().strip()
    path = Path(override_path)
    raw = _read_json(path)
    if ns_key in raw and isinstance(raw[ns_key], dict):
        raw[ns_key].pop(code_key, None)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return get_code_map_config(path)


def get_e_payments_config() -> dict[str, Any]:
    """讀取電子支付業者（387-397 專營電支與 808 玉山兼營電支）關鍵字與別稱對照表。"""
    raw = _read_json(EPAYMENTS_CONFIG_PATH)
    providers = raw.get("providers")
    return {
        "description": str(raw.get("description") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "providers": [p for p in providers if isinstance(p, dict)] if isinstance(providers, list) else [],
    }
