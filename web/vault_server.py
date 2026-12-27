"""本機憑證保險箱網頁管理伺服器（僅監聽 127.0.0.1，零外部 Web 框架依賴）。

HTML、CSS、JS 已分離至：
- `web/templates/vault.html`
- `web/static/vault.css`
- `web/static/vault.js`

啟動方式（根目錄入口）：
    py -3.14 -m web.dashboard_server
"""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core.institutions import (
    INSTITUTION_ORDER,
    catalog_payload,
    get_field_label,
    get_institution,
    validate_field_value,
)
from core.vault import DEFAULT_ACCOUNT_LABEL, DEFAULT_VAULT_PATH, EncryptedVault, VaultError

HOST = "127.0.0.1"
PORT = 8765

_WEB_DIR = Path(__file__).resolve().parent
_TEMPLATE_PATH = _WEB_DIR / "templates" / "vault.html"
_STATIC_DIR = _WEB_DIR / "static"


def mask_field_value(field_key: str, value: str) -> str:
    """依欄位類型產生預設遮罩文字。

    - 電子票證卡號 (`card_no`)：顯示前 4 後 4
    - 身分證字號 (`id_no`)：顯示前 3 後 3
    - 其他敏感欄位：全遮罩
    """
    key = field_key.strip().lower()
    raw = (value or "").strip()
    if not raw:
        return ""

    if key == "card_no":
        compact = raw.replace(" ", "").replace("-", "")
        if len(compact) > 8:
            return f"{compact[:4]}{'*' * (len(compact) - 8)}{compact[-4:]}"
        if len(compact) >= 4:
            return f"{compact[:2]}{'*' * max(2, len(compact) - 4)}{compact[-2:]}"
        return "*" * len(compact)

    if key == "id_no":
        if len(raw) > 6:
            return f"{raw[:3]}{'*' * (len(raw) - 6)}{raw[-3:]}"
        return "•" * max(4, len(raw))

    if key in {"birthday_mmdd", "id_last4"}:
        return "••••"

    return "••••••••"


IDLE_LOCK_SECONDS = 1800  # 閒置 30 分鐘自動清除記憶體金鑰
MAX_UNLOCK_FAILURES = 5
UNLOCK_COOLDOWN_SECONDS = 30


def _is_allowed_host(host_header: str) -> bool:
    """僅允許本機 loopback Host，防範 DNS rebinding。"""
    raw = (host_header or "").strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        host_only = raw.split("]", 1)[0].lstrip("[")
    else:
        host_only = raw.split(":", 1)[0]
    return host_only in ("127.0.0.1", "localhost", "::1")


class _SessionState:
    def __init__(self, vault: EncryptedVault) -> None:
        import time

        self._time = time
        self.vault = vault
        self.csrf_token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self._key: bytes | None = None
        self._last_active: float = 0.0
        self._failed_attempts: int = 0
        self._locked_until: float = 0.0

    def _expire_if_idle_locked(self) -> None:
        if self._key is not None and (self._time.monotonic() - self._last_active) > IDLE_LOCK_SECONDS:
            self._key = None
            self._last_active = 0.0

    @property
    def unlocked(self) -> bool:
        with self.lock:
            self._expire_if_idle_locked()
            return self._key is not None

    def set_key(self, key: bytes) -> None:
        with self.lock:
            self._key = key
            self._last_active = self._time.monotonic()
            self._failed_attempts = 0
            self._locked_until = 0.0

    def get_key(self) -> bytes | None:
        with self.lock:
            self._expire_if_idle_locked()
            if self._key is not None:
                self._last_active = self._time.monotonic()
            return self._key

    def check_unlock_allowed(self) -> int:
        """若仍在暴力破解冷卻期，回傳剩餘秒數；否則回傳 0。"""
        with self.lock:
            rem = self._locked_until - self._time.monotonic()
            return int(rem) + 1 if rem > 0 else 0

    def record_unlock_failure(self) -> int:
        """記錄一次解鎖失敗；若達上限則啟動冷卻並回傳冷卻秒數。"""
        with self.lock:
            self._failed_attempts += 1
            if self._failed_attempts >= MAX_UNLOCK_FAILURES:
                self._locked_until = self._time.monotonic() + UNLOCK_COOLDOWN_SECONDS
                self._failed_attempts = 0
                return UNLOCK_COOLDOWN_SECONDS
            return 0

    def clear(self) -> None:
        with self.lock:
            self._key = None
            self._last_active = 0.0


def _build_html(csrf_token: str) -> str:
    """讀取 `web/templates/vault.html` 並填入 CSRF token 與機構目錄。"""
    template = _TEMPLATE_PATH.read_text(encoding="utf-8")
    config_json = json.dumps(
        {"csrf": csrf_token, "catalog": catalog_payload()},
        ensure_ascii=False,
    )
    return template.replace('{"csrf":"","catalog":[]}', config_json)


def _resolve_static_file(url_path: str) -> Path | None:
    """安全解析 `/static/<filename>` 對應的本機檔案，防止路徑穿越。"""
    prefix = "/static/"
    if not url_path.startswith(prefix):
        return None
    rel = url_path[len(prefix) :].lstrip("/")
    if not rel or "/" in rel or "\\" in rel or ".." in rel:
        return None
    candidate = (_STATIC_DIR / rel).resolve()
    try:
        candidate.relative_to(_STATIC_DIR.resolve())
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _serialize_accounts(
    vault: EncryptedVault, key: bytes
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_entries = vault.list_entries_detailed()
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    flat_entries: list[dict[str, Any]] = []

    for inst_key, acct_label, fld_key, updated_at in raw_entries:
        # 隱藏爬蟲自動寫入的銀行完整帳號項目（僅供本人帳號／顯示端解密讀取，不顯示於憑證管理列表）
        if fld_key == "account_no" and "::" in str(acct_label or ""):
            continue
        inst = get_institution(inst_key)
        plain = vault.get_secret(inst_key, fld_key, key, account_label=acct_label) or ""
        masked = mask_field_value(fld_key, plain)
        fld_label = get_field_label(fld_key)

        flat_entries.append(
            {
                "institution": inst_key,
                "account_label": acct_label,
                "institution_code": inst.code if inst else inst_key,
                "institution_label": inst.display_label if inst else inst_key,
                "category": inst.category if inst else "other",
                "group": inst.group if inst else "其他機構",
                "field": fld_key,
                "field_label": fld_label,
                "masked": masked,
                "updated_at": updated_at,
            }
        )

        gkey = (inst_key, acct_label)
        if gkey not in grouped:
            grouped[gkey] = {
                "institution": inst_key,
                "account_label": acct_label,
                "institution_code": inst.code if inst else inst_key,
                "institution_label": inst.display_label if inst else inst_key,
                "category": inst.category if inst else "other",
                "group": inst.group if inst else "其他機構",
                "fields": {},
                "updated_at": updated_at,
            }
        grouped[gkey]["fields"][fld_key] = {
            "label": fld_label,
            "masked": masked,
            "updated_at": updated_at,
        }
        if updated_at > grouped[gkey]["updated_at"]:
            grouped[gkey]["updated_at"] = updated_at

    def _acct_sort(item: dict[str, Any]) -> tuple[int, str, str]:
        inst_key = item["institution"].lower()
        return (INSTITUTION_ORDER.get(inst_key, 9999), inst_key, item["account_label"])

    accounts = sorted(grouped.values(), key=_acct_sort)
    return accounts, flat_entries


def _make_handler(state: _SessionState) -> type[BaseHTTPRequestHandler]:
    class VaultHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # 不在終端機記錄請求內容或憑證相關細節
            return

        def _send_bytes(
            self,
            raw: bytes,
            content_type: str,
            status: int = HTTPStatus.OK,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(raw, "application/json; charset=utf-8", status)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _check_csrf(self) -> bool:
            token = self.headers.get("X-CSRF-Token", "")
            return secrets.compare_digest(token, state.csrf_token)

        def _require_unlocked(self) -> bytes | None:
            key = state.get_key()
            if key is None:
                self._send_json(
                    {"error": "保險箱已鎖定，請先輸入主密碼解鎖。"}, HTTPStatus.UNAUTHORIZED
                )
                return None
            return key

        def do_GET(self) -> None:  # noqa: N802
            if not _is_allowed_host(self.headers.get("Host", "")):
                self._send_json({"error": "不允許的 Host 標頭。"}, HTTPStatus.FORBIDDEN)
                return
            path = urlparse(self.path).path
            if path == "/":
                body = _build_html(state.csrf_token).encode("utf-8")
                self._send_bytes(body, "text/html; charset=utf-8")
                return

            if path.startswith("/static/"):
                static_file = _resolve_static_file(path)
                if static_file is None:
                    self._send_json({"error": "Static file not found"}, HTTPStatus.NOT_FOUND)
                    return
                mime, _ = mimetypes.guess_type(static_file.name)
                if static_file.suffix == ".css":
                    content_type = "text/css; charset=utf-8"
                elif static_file.suffix == ".js":
                    content_type = "application/javascript; charset=utf-8"
                else:
                    content_type = mime or "application/octet-stream"
                self._send_bytes(static_file.read_bytes(), content_type)
                return

            if path == "/api/status":
                self._send_json(
                    {
                        "exists": state.vault.exists(),
                        "unlocked": state.unlocked,
                    }
                )
                return

            if path == "/api/institutions":
                self._send_json({"institutions": catalog_payload()})
                return

            if path == "/api/entries":
                key = self._require_unlocked()
                if key is None:
                    return
                accounts, entries = _serialize_accounts(state.vault, key)
                self._send_json({"accounts": accounts, "entries": entries})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if not _is_allowed_host(self.headers.get("Host", "")):
                self._send_json({"error": "不允許的 Host 標頭。"}, HTTPStatus.FORBIDDEN)
                return
            if not self._check_csrf():
                self._send_json(
                    {"error": "CSRF 驗證失敗，請重新整理頁面。"}, HTTPStatus.FORBIDDEN
                )
                return

            path = urlparse(self.path).path
            try:
                data = self._read_json()
            except Exception:
                self._send_json({"error": "無效的 JSON 請求格式。"}, HTTPStatus.BAD_REQUEST)
                return

            try:
                if path == "/api/unlock":
                    wait_sec = state.check_unlock_allowed()
                    if wait_sec > 0:
                        self._send_json(
                            {"error": f"嘗試次數過多，請於 {wait_sec} 秒後再試。"},
                            HTTPStatus.TOO_MANY_REQUESTS,
                        )
                        return
                    password = str(data.get("password", ""))
                    try:
                        key = state.vault.unlock(password)
                    except VaultError as exc:
                        cooldown = state.record_unlock_failure()
                        msg = str(exc)
                        if cooldown > 0:
                            msg = f"{msg}（錯誤次數過多，已暫停解鎖 {cooldown} 秒）"
                        self._send_json({"error": msg}, HTTPStatus.BAD_REQUEST)
                        return
                    state.set_key(key)
                    self._send_json({"ok": True})
                    return

                if path == "/api/lock":
                    state.clear()
                    self._send_json({"ok": True})
                    return

                key = self._require_unlocked()
                if key is None:
                    return

                if path == "/api/secret":
                    inst = str(data.get("institution", "")).strip()
                    acct = str(data.get("account_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    fld = str(data.get("field", "")).strip()
                    val = str(data.get("value", "")).strip()
                    err = validate_field_value(inst, fld, val)
                    if not inst or err:
                        self._send_json(
                            {"error": err or "機構、欄位與值皆不可為空。"},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return
                    state.vault.set_secret(inst, fld, val, key, account_label=acct)
                    self._send_json({"ok": True})
                    return

                if path == "/api/secret/batch":
                    inst = str(data.get("institution", "")).strip().lower()
                    acct = str(data.get("account_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    raw_fields = data.get("fields")
                    if not inst or not isinstance(raw_fields, dict) or not raw_fields:
                        self._send_json(
                            {"error": "請選擇機構並至少輸入一個欄位。"},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return

                    inst_def = get_institution(inst)
                    allowed_keys = {f.key for f in inst_def.fields} if inst_def else None

                    validated: list[tuple[str, str]] = []
                    for fld_name, raw_val in raw_fields.items():
                        fld_key = str(fld_name).strip().lower()
                        val = str(raw_val).strip()
                        if not val:
                            continue
                        if allowed_keys is not None and fld_key not in allowed_keys:
                            self._send_json(
                                {"error": f"機構 {inst_def.display_label} 不支援欄位「{fld_key}」。"},
                                HTTPStatus.BAD_REQUEST,
                            )
                            return
                        err = validate_field_value(inst, fld_key, val)
                        if err:
                            self._send_json({"error": err}, HTTPStatus.BAD_REQUEST)
                            return
                        validated.append((fld_key, val))

                    if not validated:
                        self._send_json(
                            {"error": "尚未輸入任何有效欄位值。"}, HTTPStatus.BAD_REQUEST
                        )
                        return

                    saved_keys: list[str] = []
                    for fld_key, val in validated:
                        state.vault.set_secret(inst, fld_key, val, key, account_label=acct)
                        saved_keys.append(fld_key)
                    self._send_json({"ok": True, "saved": saved_keys, "account_label": acct})
                    return

                if path == "/api/account/reveal":
                    inst = str(data.get("institution", "")).strip().lower()
                    acct = str(data.get("account_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    fields: dict[str, str] = {}
                    for e_inst, e_acct, e_fld, _upd in state.vault.list_entries_detailed():
                        if e_inst == inst and e_acct == acct:
                            val = state.vault.get_secret(e_inst, e_fld, key, account_label=e_acct)
                            if val is not None:
                                fields[e_fld] = val
                    if not fields:
                        self._send_json(
                            {"error": "找不到指定帳戶／卡片資料。"}, HTTPStatus.NOT_FOUND
                        )
                        return
                    self._send_json({"fields": fields})
                    return

                if path == "/api/account/rename":
                    inst = str(data.get("institution", "")).strip().lower()
                    old_label = str(data.get("old_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    new_label = str(data.get("new_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    renamed_count = state.vault.rename_account(inst, old_label, new_label, key)
                    self._send_json(
                        {"ok": True, "renamed_count": renamed_count, "new_label": new_label}
                    )
                    return

                if path == "/api/account/delete":
                    inst = str(data.get("institution", "")).strip().lower()
                    acct = str(data.get("account_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    deleted_count = state.vault.delete_account(inst, acct)
                    self._send_json({"ok": True, "deleted_count": deleted_count})
                    return

                if path == "/api/secret/reveal":
                    inst = str(data.get("institution", "")).strip()
                    acct = str(data.get("account_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    fld = str(data.get("field", "")).strip()
                    val = state.vault.get_secret(inst, fld, key, account_label=acct)
                    if val is None:
                        self._send_json({"error": "找不到指定欄位。"}, HTTPStatus.NOT_FOUND)
                        return
                    self._send_json({"value": val})
                    return

                if path == "/api/secret/delete":
                    inst = str(data.get("institution", "")).strip()
                    acct = str(data.get("account_label", DEFAULT_ACCOUNT_LABEL)).strip() or DEFAULT_ACCOUNT_LABEL
                    fld = str(data.get("field", "")).strip()
                    deleted = state.vault.delete_secret(inst, fld, account_label=acct)
                    self._send_json({"ok": True, "deleted": deleted})
                    return

                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            except VaultError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    return VaultHandler


# 網頁伺服器一律由 main.py 啟動，不在此模組提供獨立啟動或自動開瀏覽器入口。
