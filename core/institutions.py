"""台灣金融機構、證券商總公司與電子票證代碼及憑證欄位定義。

排序規則：
1. 銀行及郵局：依金融機構三碼代碼升冪排列（含金管會銀行局 38 家本國銀行、
   中華郵政 700、以及主要外商銀行在台分行）。
2. 證券商總公司：僅列國泰（8880）、華南永昌（9300）、永豐金（9A00）、
   台新（9B00，115/4/6 合併元富證券後由原 8150 變更為 9B00）。
3. 電子票證：悠遊卡（easycard）、一卡通（ipass）、愛金卡（icash）。

憑證欄位規則：
- 銀行及郵局：身分證號碼（id_no）、使用者代號（user_id）、密碼（password）
- 證券商總公司：身分證號碼（id_no）、密碼（password）
- 悠遊卡：卡號（card_no）、生日月日（birthday_mmdd）
- 一卡通：卡號（card_no）、身分證末四碼（id_last4）
- 愛金卡：卡號（card_no）、身分證字號（id_no）
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class FieldDef:
    """單一憑證輸入欄位定義。"""

    key: str
    label: str
    placeholder: str
    input_type: str = "password"
    max_length: int | None = None
    hint: str = ""


@dataclass(frozen=True)
class InstitutionDef:
    """金融機構／證券商／電子票證定義。"""

    code: str
    name: str
    category: str  # "bank" | "securities" | "e_ticket"
    group: str
    fields: tuple[FieldDef, ...]
    note: str = ""

    @property
    def storage_key(self) -> str:
        """對應 vault.py 的小寫 institution 鍵值。"""
        return self.code.strip().lower()

    @property
    def display_label(self) -> str:
        return f"{self.code} {self.name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "storage_key": self.storage_key,
            "name": self.name,
            "display_label": self.display_label,
            "category": self.category,
            "group": self.group,
            "note": self.note,
            "fields": [asdict(f) for f in self.fields],
        }


# ---------------------------------------------------------------------------
# 各類型必填欄位範本
# ---------------------------------------------------------------------------

BANK_FIELDS: tuple[FieldDef, ...] = (
    FieldDef(
        key="id_no",
        label="身分證號碼",
        placeholder="例如 A123456789",
        input_type="password",
        max_length=10,
        hint="英文大寫開頭共 10 碼",
    ),
    FieldDef(
        key="user_id",
        label="使用者代號",
        placeholder="網路銀行使用者代號",
        input_type="password",
    ),
    FieldDef(
        key="password",
        label="密碼",
        placeholder="網路銀行登入密碼",
        input_type="password",
    ),
)

SECURITIES_FIELDS: tuple[FieldDef, ...] = (
    FieldDef(
        key="id_no",
        label="身分證號碼",
        placeholder="例如 A123456789",
        input_type="password",
        max_length=10,
        hint="英文大寫開頭共 10 碼",
    ),
    FieldDef(
        key="password",
        label="密碼",
        placeholder="證券電子下單／登入密碼",
        input_type="password",
    ),
)

SINOPAC_SECURITIES_FIELDS: tuple[FieldDef, ...] = (
    FieldDef(
        key="api_key",
        label="Shioaji API Key",
        placeholder="純帳務查詢用 API Key",
        input_type="password",
        hint="建議僅勾選查詢所需權限且不啟用 CA 憑證",
    ),
    FieldDef(
        key="secret_key",
        label="Shioaji Secret Key",
        placeholder="對應的 Secret Key",
        input_type="password",
        hint="與 API Key 搭配使用，加密儲存於本機 data/vault.db",
    ),
    FieldDef(
        key="id_no",
        label="身分證號碼（選填）",
        placeholder="例如 A123456789",
        input_type="password",
        max_length=10,
        hint="純帳務 API 同步無須填寫",
    ),
    FieldDef(
        key="password",
        label="密碼（選填）",
        placeholder="證券網站登入密碼",
        input_type="password",
        hint="純帳務 API 同步無須填寫",
    ),
)

EASYCARD_FIELDS: tuple[FieldDef, ...] = (
    FieldDef(
        key="card_no",
        label="卡號",
        placeholder="悠遊卡外觀卡號",
        input_type="password",
        max_length=16,
    ),
    FieldDef(
        key="birthday_mmdd",
        label="生日月日",
        placeholder="4 碼 MMDD，例如 0815",
        input_type="password",
        max_length=4,
        hint="請輸入 4 碼數字（月月日日）",
    ),
)

IPASS_FIELDS: tuple[FieldDef, ...] = (
    FieldDef(
        key="card_no",
        label="卡號",
        placeholder="一卡通外觀卡號",
        input_type="password",
        max_length=16,
    ),
    FieldDef(
        key="id_last4",
        label="身分證末四碼",
        placeholder="4 碼數字，例如 5678",
        input_type="password",
        max_length=4,
        hint="請輸入身分證字號末 4 碼數字",
    ),
)

ICASH_FIELDS: tuple[FieldDef, ...] = (
    FieldDef(
        key="card_no",
        label="卡號",
        placeholder="icash 2.0 卡片背面 16 碼卡號",
        input_type="password",
        max_length=16,
    ),
    FieldDef(
        key="id_no",
        label="身分證字號",
        placeholder="例如 A123456789",
        input_type="password",
        max_length=10,
        hint="英文大寫開頭共 10 碼",
    ),
)


# ---------------------------------------------------------------------------
# 1. 銀行及郵局（依 3 碼代碼升冪排列）
# ---------------------------------------------------------------------------

def _load_raw_banks() -> tuple[tuple[str, str, str], ...]:
    """自 `config/banks.json` 讀取銀行清單作為單一來源（不再於程式碼內保留重複清單）。"""
    from core.config_store import get_banks_config

    cfg = get_banks_config()
    items = cfg.get("banks") or []
    return tuple(
        (str(b.get("code", "")).strip(), str(b.get("name", "")).strip(), str(b.get("note", "")).strip())
        for b in items
        if b.get("code") and b.get("name")
    )


_RAW_BANKS: tuple[tuple[str, str, str], ...] = _load_raw_banks()

BANKS: tuple[InstitutionDef, ...] = tuple(
    InstitutionDef(
        code=code,
        name=name,
        category="bank",
        group="銀行及郵局",
        fields=BANK_FIELDS,
        note=note,
    )
    for code, name, note in sorted(_RAW_BANKS, key=lambda x: x[0])
)


# ---------------------------------------------------------------------------
# 2. 證券商總公司（僅國泰、華南永昌、永豐金、台新；依代碼升冪排列）
# ---------------------------------------------------------------------------

SECURITIES: tuple[InstitutionDef, ...] = (
    InstitutionDef(
        code="8880",
        name="國泰綜合證券",
        category="securities",
        group="證券商總公司",
        fields=SECURITIES_FIELDS,
        note="總公司代號",
    ),
    InstitutionDef(
        code="9300",
        name="華南永昌綜合證券",
        category="securities",
        group="證券商總公司",
        fields=SECURITIES_FIELDS,
        note="總公司代號",
    ),
    InstitutionDef(
        code="9A00",
        name="永豐金證券",
        category="securities",
        group="證券商總公司",
        fields=SINOPAC_SECURITIES_FIELDS,
        note="支援 Shioaji 純帳務 API（無須下單 CA 憑證）",
    ),
    InstitutionDef(
        code="9B00",
        name="台新綜合證券",
        category="securities",
        group="證券商總公司",
        fields=SECURITIES_FIELDS,
        note="總公司代號（2026/04/06 合併元富後由原 8150 變更為 9B00）",
    ),
)


# ---------------------------------------------------------------------------
# 3. 電子票證
# ---------------------------------------------------------------------------

E_TICKETS: tuple[InstitutionDef, ...] = (
    InstitutionDef(
        code="easycard",
        name="悠遊卡",
        category="e_ticket",
        group="電子票證",
        fields=EASYCARD_FIELDS,
        note="需輸入卡號與生日月日（MMDD）",
    ),
    InstitutionDef(
        code="ipass",
        name="一卡通",
        category="e_ticket",
        group="電子票證",
        fields=IPASS_FIELDS,
        note="需輸入卡號與身分證末四碼",
    ),
    InstitutionDef(
        code="icash",
        name="愛金卡",
        category="e_ticket",
        group="電子票證",
        fields=ICASH_FIELDS,
        note="需輸入卡號與身分證字號",
    ),
)


# ---------------------------------------------------------------------------
# 統一索引與輔助函式
# ---------------------------------------------------------------------------

INSTITUTION_LIST: tuple[InstitutionDef, ...] = BANKS + SECURITIES + E_TICKETS
INSTITUTIONS: dict[str, InstitutionDef] = {
    inst.storage_key: inst for inst in INSTITUTION_LIST
}
INSTITUTION_ORDER: dict[str, int] = {
    inst.storage_key: idx for idx, inst in enumerate(INSTITUTION_LIST)
}

FIELD_LABELS: dict[str, str] = {
    "id_no": "身分證號碼",
    "user_id": "使用者代號",
    "password": "密碼",
    "card_no": "卡號",
    "birthday_mmdd": "生日月日",
    "id_last4": "身分證末四碼",
    "branch_code": "分行代碼",
    "api_key": "Shioaji API Key",
    "secret_key": "Shioaji Secret Key",
}


def get_institution(code: str) -> InstitutionDef | None:
    return INSTITUTIONS.get(code.strip().lower())


def get_field_label(field_key: str) -> str:
    return FIELD_LABELS.get(field_key.strip().lower(), field_key)


def validate_field_value(institution_code: str, field_key: str, value: str) -> str | None:
    """檢查特定欄位格式，回傳錯誤訊息；通過時回傳 None。"""
    key = field_key.strip().lower()
    val = value.strip()
    if not val:
        return f"「{get_field_label(key)}」不可為空。"

    if key == "birthday_mmdd":
        if not re.fullmatch(r"\d{4}", val):
            return "「生日月日」必須為 4 碼數字（MMDD，例如 0815）。"
        mm, dd = int(val[:2]), int(val[2:])
        if not (1 <= mm <= 12 and 1 <= dd <= 31):
            return "「生日月日」月份需為 01–12、日期需為 01–31。"

    if key == "id_last4":
        if not re.fullmatch(r"\d{4}", val):
            return "「身分證末四碼」必須為 4 碼數字。"

    return None


def catalog_payload() -> list[dict[str, Any]]:
    """回傳給前端網頁介面的完整機構清單（已依類別與代碼排序）。"""
    return [inst.to_dict() for inst in INSTITUTION_LIST]
