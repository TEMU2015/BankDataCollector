"""本機互動式交易總覽伺服器（僅綁定 127.0.0.1，支援分類式編輯、行程連結／解除與稽核查詢）。

啟動方式：
    py -3.14 -m web.dashboard_server
"""

from __future__ import annotations

import json
import secrets
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import mimetypes
from core.db import (
    DEFAULT_DB_PATH,
    apply_rules_to_existing_transactions,
    build_code_map_from_overrides,
    delete_bank_counterparty_alias,
    delete_custom_rule,
    get_bank_data,
    get_category_rules_data,
    get_connection,
    get_dashboard_data,
    get_securities_data,
    link_trip,
    list_bank_counterparty_aliases,
    preview_rules_application,
    rename_account,
    save_code_map_json,
    save_custom_rule,
    toggle_builtin_rule,
    toggle_custom_rule,
    undo_last_trip_link,
    unlink_trip,
    update_account_order,
    update_bank_tx_fields,
    update_bank_tx_user_note,
    update_transaction_override,
    upsert_bank_counterparty_alias,
)
from core.vault import DEFAULT_VAULT_PATH, EncryptedVault, VaultError
from web.dashboard import render_dashboard_html
from web.vault_server import (
    _SessionState as _VaultSessionState,
    _build_html as _build_vault_html,
    _make_handler as _make_vault_handler,
    _resolve_static_file as _resolve_vault_static_file,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766


class _DashboardState:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.csrf_token = secrets.token_urlsafe(32)
        self.vault_state = _VaultSessionState(EncryptedVault(DEFAULT_VAULT_PATH))
        # 共用 CSRF token 讓內嵌 /vault-app 與主頁行為一致
        self.vault_state.csrf_token = self.csrf_token


def _mask_first4_last4(raw: str) -> str:
    compact = (raw or "").replace(" ", "").replace("-", "").strip()
    if len(compact) > 8:
        return f"{compact[:4]}****{compact[-4:]}"
    if len(compact) >= 4:
        return f"{compact[:2]}****{compact[-2:]}"
    return "*" * len(compact)


def _match_vault_entry(state: _DashboardState, acc: dict[str, Any]) -> tuple[str, str] | None:
    key = state.vault_state.get_key()
    if key is None:
        return None
    masked = str(acc.get("masked_no") or "").replace(" ", "").replace("-", "")
    digits = "".join(ch for ch in masked if ch.isdigit())
    tail = digits[-5:] if len(digits) >= 5 else (masked[-4:] if len(masked) >= 4 else "")
    if not tail:
        return None
    target_inst = str(acc.get("institution_code") or "").strip().lower()
    fallback_same_inst: tuple[str, str] | None = None
    fallback_any: tuple[str, str] | None = None
    last4 = tail[-4:] if len(tail) >= 4 else ""
    for inst_key, acct_label, fld_key, _upd in state.vault_state.vault.list_entries_detailed():
        if fld_key not in ("card_no", "account_no"):
            continue
        same_inst = bool(target_inst and str(inst_key or "").strip().lower() == target_inst)
        plain = state.vault_state.vault.get_secret(inst_key, fld_key, key, account_label=acct_label) or ""
        compact = plain.replace(" ", "").replace("-", "").strip()
        if not compact:
            continue
        if len(tail) >= 5 and compact.endswith(tail):
            if same_inst or not target_inst:
                return compact, str(acct_label or "").strip()
            if fallback_any is None:
                fallback_any = (compact, str(acct_label or "").strip())
        elif last4 and compact.endswith(last4):
            if same_inst and fallback_same_inst is None:
                fallback_same_inst = (compact, str(acct_label or "").strip())
            elif fallback_any is None:
                fallback_any = (compact, str(acct_label or "").strip())
    return fallback_same_inst or fallback_any


def _match_vault_number(state: _DashboardState, acc: dict[str, Any]) -> str | None:
    matched = _match_vault_entry(state, acc)
    return matched[0] if matched else None


def _sync_vault_labels_to_db(state: _DashboardState, accounts: list[dict[str, Any]] | None = None) -> int:
    key = state.vault_state.get_key()
    if key is None:
        return 0
    if accounts is None:
        with get_connection(state.db_path) as conn:
            accounts = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT a.id, a.alias, a.masked_no, i.name AS institution_name
                    FROM accounts a
                    JOIN institutions i ON a.institution_id = i.id
                    """
                ).fetchall()
            ]
    updates: list[tuple[str, int]] = []
    for acc in accounts:
        matched = _match_vault_entry(state, acc)
        if not matched:
            continue
        _full, acct_label = matched
        if not acct_label or acct_label == "default" or "::" in acct_label:
            continue
        inst_name = str(acc.get("institution_name") or "").strip()
        new_alias = f"{inst_name} ({acct_label})" if inst_name else acct_label
        if str(acc.get("alias") or "").strip() != new_alias:
            updates.append((new_alias, int(acc["id"])))
            acc["alias"] = new_alias
            acc["card_display_name"] = acct_label
            acc["account_label"] = acct_label
    if updates:
        with get_connection(state.db_path) as conn:
            conn.executemany("UPDATE accounts SET alias = ? WHERE id = ?", updates)
    return len(updates)


def _enrich_dashboard_with_vault(state: _DashboardState, data: dict[str, Any]) -> dict[str, Any]:
    key = state.vault_state.get_key()
    accounts = data.get("accounts") or []
    if key is not None:
        _sync_vault_labels_to_db(state, accounts)
    for acc in accounts:
        if key is None:
            acc["display_masked_no"] = str(acc.get("masked_no") or "")
            acc["has_full_no"] = False
            continue
        matched = _match_vault_entry(state, acc)
        if matched:
            full, acct_label = matched
            acc["display_masked_no"] = full
            acc["full_account_no"] = full
            acc["has_full_no"] = True
            if acct_label and acct_label != "default" and "::" not in acct_label:
                acc["card_display_name"] = acct_label
        else:
            acc["display_masked_no"] = str(acc.get("masked_no") or "")
            acc["has_full_no"] = False
    return data


def _get_bank_data_enriched(state: _DashboardState) -> dict[str, Any]:
    """讀取銀行資料並自動將已解鎖保險箱的完整本人帳號納入戶名辨識對照。"""
    key = state.vault_state.get_key()
    extra_own: list[dict[str, Any]] = []
    if key is not None:
        dash = get_dashboard_data(state.db_path)
        for acc in dash.get("accounts") or []:
            inst_group = str(acc.get("institution_group") or "")
            if inst_group != "銀行" and str(acc.get("account_type") or "") not in ("bank", "savings"):
                continue
            matched = _match_vault_entry(state, acc)
            if matched and matched[0]:
                extra_own.append(
                    {
                        "id": None,
                        "bank_code": str(acc.get("institution_code") or "").strip(),
                        "account_pattern": str(matched[0]).strip(),
                        "alias": str(acc.get("alias") or "").strip(),
                        "note": "已同步本人帳戶（保險箱全碼）",
                        "is_own_account": 1,
                        "source_account_id": int(acc["id"]),
                        "default_category": "帳戶互轉",
                    }
                )
    return get_bank_data(state.db_path, extra_own_aliases=extra_own or None)


def _make_handler(state: _DashboardState):
    _VaultHandler = _make_vault_handler(state.vault_state)
    _VAULT_GET_PATHS = {"/api/status", "/api/institutions", "/api/entries"}
    _VAULT_POST_PATHS = {
        "/api/unlock",
        "/api/lock",
        "/api/secret",
        "/api/secret/batch",
        "/api/account/reveal",
        "/api/account/rename",
        "/api/account/delete",
        "/api/secret/reveal",
        "/api/secret/delete",
    }

    class DashboardHandler(_VaultHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_dash_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, status: int, html_text: str) -> None:
            raw = html_text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(body.decode("utf-8"))

        def _render_page(self, active_page: str, selected_account_id: int | None = None) -> None:
            from core.db import is_test_db_path, is_test_mode

            data = _enrich_dashboard_with_vault(state, get_dashboard_data(state.db_path))
            html_text = render_dashboard_html(
                data,
                editable=True,
                csrf_token=state.csrf_token,
                active_page=active_page,
                selected_account_id=selected_account_id,
            )
            if is_test_mode() or is_test_db_path(state.db_path):
                banner = (
                    '<div style="position:sticky;top:0;z-index:9999;background:#f59e0b;color:#111827;'
                    'padding:8px 16px;font-size:13px;font-weight:700;text-align:center;'
                    'border-bottom:2px solid #b45309;letter-spacing:0.3px;">'
                    f'測試模式（TEST MODE）— 目前使用 {state.db_path.name}，所有修改不會影響正式資料庫'
                    '</div>'
                )
                body_idx = html_text.lower().find("<body")
                if body_idx >= 0:
                    close_idx = html_text.find(">", body_idx)
                    if close_idx >= 0:
                        html_text = html_text[: close_idx + 1] + banner + html_text[close_idx + 1 :]
            self._send_html(HTTPStatus.OK, html_text)

        def do_GET(self) -> None:  # noqa: N802
            from web.vault_server import _is_allowed_host

            if not _is_allowed_host(self.headers.get("Host", "")):
                self._send_dash_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "不允許的 Host 標頭。"})
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"

            if path in _VAULT_GET_PATHS or path.startswith("/static/"):
                super().do_GET()
                return

            if path == "/vault-app":
                self._send_html(HTTPStatus.OK, _build_vault_html(state.vault_state.csrf_token))
                return

            if path in ("/", "/index.html", "/overview"):
                self._render_page("overview")
                return

            if path == "/accounts":
                self._render_page("accounts")
                return

            if path.startswith("/accounts/"):
                acc_id_str = path.split("/accounts/", 1)[1].strip()
                if acc_id_str.isdigit():
                    self._render_page("account_detail", selected_account_id=int(acc_id_str))
                    return
                self._send_dash_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "無效的帳戶編號"})
                return

            if path == "/transactions":
                self._render_page("transactions")
                return

            if path == "/raw":
                self._render_page("raw")
                return

            if path == "/rules":
                self._render_page("rules")
                return

            if path == "/naming":
                self._render_page("naming")
                return

            if path == "/api/own-accounts":
                key = state.vault_state.get_key()
                dash = get_dashboard_data(state.db_path)
                synced_own: list[dict[str, Any]] = []
                for acc in dash.get("accounts") or []:
                    inst_group = str(acc.get("institution_group") or "")
                    if inst_group != "銀行" and str(acc.get("account_type") or "") not in ("bank", "savings"):
                        continue
                    full_no = ""
                    if key is not None:
                        matched = _match_vault_entry(state, acc)
                        if matched:
                            full_no = str(matched[0] or "").strip()
                    synced_own.append(
                        {
                            "account_id": int(acc["id"]),
                            "bank_code": str(acc.get("institution_code") or ""),
                            "bank_name": str(acc.get("institution_name") or ""),
                            "alias": str(acc.get("alias") or ""),
                            "masked_no": str(acc.get("masked_no") or ""),
                            "full_account_no": full_no,
                            "currency": str(acc.get("currency") or "TWD"),
                            "default_category": "帳戶互轉",
                        }
                    )
                synced_own.sort(
                    key=lambda a: (
                        str(a.get("bank_code") or "ZZZ"),
                        str(a.get("full_account_no") or a.get("masked_no") or ""),
                    )
                )
                bank_data = _get_bank_data_enriched(state)
                custom_own = [
                    a for a in (bank_data.get("aliases") or [])
                    if a.get("is_own_account")
                ]
                custom_own.sort(
                    key=lambda a: (
                        str(a.get("bank_code") or "ZZZ"),
                        str(a.get("account_pattern") or ""),
                    )
                )
                matched_full_count = sum(1 for a in synced_own if a["full_account_no"])
                self._send_dash_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "vault_unlocked": key is not None,
                        "matched_full_count": matched_full_count,
                        "synced_accounts": synced_own,
                        "custom_own_accounts": custom_own,
                    },
                )
                return

            if path == "/vault":
                self._render_page("vault")
                return

            if path == "/api/rules":
                rules_data = get_category_rules_data(state.db_path)
                self._send_dash_json(HTTPStatus.OK, {"ok": True, **rules_data})
                return

            if path == "/api/dashboard":
                data = _enrich_dashboard_with_vault(state, get_dashboard_data(state.db_path))
                self._send_dash_json(HTTPStatus.OK, {"ok": True, "data": data})
                return

            if path == "/api/code-map":
                code_map = build_code_map_from_overrides(state.db_path)
                self._send_dash_json(HTTPStatus.OK, {"ok": True, "code_map": code_map})
                return

            if path == "/api/securities":
                sec_data = get_securities_data(state.db_path)
                self._send_dash_json(HTTPStatus.OK, {"ok": True, **sec_data})
                return

            if path == "/api/bank/counterparties":
                aliases = list_bank_counterparty_aliases(state.db_path)
                self._send_dash_json(HTTPStatus.OK, {"ok": True, "aliases": aliases})
                return

            self._send_dash_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到資源"})

        def do_POST(self) -> None:  # noqa: N802
            from web.vault_server import _is_allowed_host

            if not _is_allowed_host(self.headers.get("Host", "")):
                self._send_dash_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "不允許的 Host 標頭。"})
                return
            parsed = urlparse(self.path)
            if parsed.path in _VAULT_POST_PATHS:
                super().do_POST()
                if parsed.path in ("/api/account/rename", "/api/secret", "/api/secret/batch", "/api/unlock"):
                    try:
                        _sync_vault_labels_to_db(state)
                    except Exception:
                        pass
                return

            token = self.headers.get("X-CSRF-Token") or ""
            if not secrets.compare_digest(token, state.csrf_token):
                self._send_dash_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "CSRF 驗證失敗，請重新整理頁面。"})
                return

            try:
                payload = self._read_json()
            except Exception:
                self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "無效的 JSON 內容。"})
                return

            if parsed.path == "/api/transactions/edit":
                # 嚴格禁止修改金額、餘額與原始摘要
                forbidden = [k for k in ("amount", "balance_after", "summary", "raw_description") if k in payload]
                if forbidden:
                    self._send_dash_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "金額、交易後餘額與原始摘要不開放手動編輯。"},
                    )
                    return

                tx_id = payload.get("tx_id")
                if tx_id is None or not str(tx_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的交易 ID。"})
                    return

                try:
                    raw_meta = payload.get("structured_meta")
                    meta = raw_meta if isinstance(raw_meta, dict) else {}
                    is_merged = bool(payload.get("is_merged_trip"))
                    entry_id = payload.get("entry_tx_id")
                    exit_id = payload.get("exit_tx_id")

                    if (
                        is_merged
                        and entry_id is not None
                        and exit_id is not None
                        and str(entry_id).isdigit()
                        and str(exit_id).isdigit()
                    ):
                        # 合併旅程：進站/上車點只寫入 entry_tx，出站/下車點只寫入 exit_tx，
                        # 路線與營運公司／分類同步套用到兩筆，且不覆寫個別原始 tx_type。
                        entry_meta = {
                            k: v for k, v in meta.items()
                            if k in ("boarding_stop", "bus_route", "operator_override")
                        }
                        exit_meta = {
                            k: v for k, v in meta.items()
                            if k in ("alighting_stop", "youbike_return_alias", "branch_name", "bus_route", "operator_override")
                        }
                        res_entry = update_transaction_override(
                            db_path=state.db_path,
                            tx_id=int(entry_id),
                            category=payload.get("category"),
                            structured_meta=entry_meta,
                        )
                        res_exit = update_transaction_override(
                            db_path=state.db_path,
                            tx_id=int(exit_id),
                            merchant_name=payload.get("merchant_name"),
                            category=payload.get("category"),
                            structured_meta=exit_meta,
                        )
                        result = {
                            "entry_tx_id": int(entry_id),
                            "exit_tx_id": int(exit_id),
                            "changed_count": res_entry["changed_count"] + res_exit["changed_count"],
                            "youbike_alias_applied": res_exit.get("youbike_alias_applied"),
                        }
                    else:
                        result = update_transaction_override(
                            db_path=state.db_path,
                            tx_id=int(tx_id),
                            merchant_name=payload.get("merchant_name"),
                            tx_type=payload.get("tx_type"),
                            category=payload.get("category"),
                            structured_meta=meta,
                        )
                    data = get_dashboard_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, "data": data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path in ("/api/trips/link", "/api/trips/unlink"):
                entry_id = payload.get("entry_tx_id")
                exit_id = payload.get("exit_tx_id")
                if entry_id is None or exit_id is None or not str(entry_id).isdigit() or not str(exit_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的行程交易 ID。"})
                    return
                try:
                    if parsed.path == "/api/trips/link":
                        result = link_trip(state.db_path, int(entry_id), int(exit_id))
                    else:
                        result = unlink_trip(state.db_path, int(entry_id), int(exit_id))
                    data = get_dashboard_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, "data": data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/trips/undo":
                try:
                    result = undo_last_trip_link(state.db_path)
                    data = get_dashboard_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, "data": data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/accounts/rename":
                account_id = payload.get("account_id")
                alias = str(payload.get("alias") or "").strip()
                if account_id is None or not str(account_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的帳戶 ID。"})
                    return
                try:
                    result = rename_account(state.db_path, int(account_id), alias)
                    data = get_dashboard_data(state.db_path)
                    bank_data = _get_bank_data_enriched(state)
                    self._send_dash_json(
                        HTTPStatus.OK,
                        {"ok": True, "result": result, "data": data, "bank_data": bank_data},
                    )
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/bank/tx/note":
                bank_tx_id = payload.get("bank_tx_id")
                user_note = str(payload.get("user_note") or "")
                if bank_tx_id is None or not str(bank_tx_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的銀行交易 ID。"})
                    return
                try:
                    result = update_bank_tx_user_note(state.db_path, int(bank_tx_id), user_note)
                    bank_data = _get_bank_data_enriched(state)
                    self._send_dash_json(
                        HTTPStatus.OK,
                        {"ok": True, "result": result, "bank_data": bank_data},
                    )
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/bank/tx/edit":
                bank_tx_id = payload.get("bank_tx_id")
                raw_fields = payload.get("fields")
                if bank_tx_id is None or not str(bank_tx_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的銀行交易 ID。"})
                    return
                if not isinstance(raw_fields, dict):
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少 fields 內容。"})
                    return
                try:
                    result = update_bank_tx_fields(state.db_path, int(bank_tx_id), raw_fields)
                    bank_data = _get_bank_data_enriched(state)
                    self._send_dash_json(
                        HTTPStatus.OK,
                        {"ok": True, "result": result, "bank_data": bank_data},
                    )
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/code-map/save":
                try:
                    result = save_code_map_json(state.db_path)
                    data = get_dashboard_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, "data": data})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/rules/builtin/toggle":
                rule_key = str(payload.get("rule_key") or "").strip()
                enabled = bool(payload.get("enabled"))
                if not rule_key:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少 rule_key。"})
                    return
                try:
                    result = toggle_builtin_rule(state.db_path, rule_key, enabled)
                    rules_data = get_category_rules_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, **rules_data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/rules/custom/save":
                rule_id = payload.get("id")
                parsed_id = int(rule_id) if rule_id is not None and str(rule_id).isdigit() else None
                try:
                    priority = int(payload.get("priority", 15))
                except (TypeError, ValueError):
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "優先順序必須為整數。"})
                    return
                try:
                    result = save_custom_rule(
                        state.db_path,
                        keyword=str(payload.get("keyword") or ""),
                        category=str(payload.get("category") or ""),
                        priority=priority,
                        rule_id=parsed_id,
                    )
                    rules_data = get_category_rules_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, **rules_data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/rules/custom/toggle":
                rule_id = payload.get("id")
                if rule_id is None or not str(rule_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的規則 ID。"})
                    return
                try:
                    result = toggle_custom_rule(state.db_path, int(rule_id), bool(payload.get("enabled")))
                    rules_data = get_category_rules_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, **rules_data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/rules/custom/delete":
                rule_id = payload.get("id")
                if rule_id is None or not str(rule_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的規則 ID。"})
                    return
                try:
                    result = delete_custom_rule(state.db_path, int(rule_id))
                    rules_data = get_category_rules_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, **rules_data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/rules/preview":
                pending_action = payload.get("pending_action")
                if pending_action is not None and not isinstance(pending_action, dict):
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "pending_action 格式錯誤。"})
                    return
                try:
                    preview = preview_rules_application(state.db_path, pending_action=pending_action)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "preview": preview})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/rules/apply":
                try:
                    result = apply_rules_to_existing_transactions(state.db_path)
                    data = _enrich_dashboard_with_vault(state, get_dashboard_data(state.db_path))
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, "data": data})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/bank/counterparties/save":
                try:
                    raw_src_id = payload.get("source_account_id")
                    src_id = int(raw_src_id) if (raw_src_id is not None and str(raw_src_id).isdigit()) else None
                    row = upsert_bank_counterparty_alias(
                        state.db_path,
                        bank_code=str(payload.get("bank_code") or ""),
                        account_pattern=str(payload.get("account_pattern") or ""),
                        alias=str(payload.get("alias") or ""),
                        note=str(payload.get("note") or ""),
                        is_own_account=bool(payload.get("is_own_account")),
                        source_account_id=src_id,
                        default_category=str(payload.get("default_category") or ""),
                    )
                    bank_data = _get_bank_data_enriched(state)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": row, "bank": bank_data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/bank/counterparties/delete":
                alias_id = payload.get("id")
                if alias_id is None or not str(alias_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的對照 ID。"})
                    return
                try:
                    result = delete_bank_counterparty_alias(state.db_path, int(alias_id))
                    bank_data = _get_bank_data_enriched(state)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, "bank": bank_data})
                except ValueError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/codemap/save":
                try:
                    from core.db import upsert_code_alias

                    ns = str(payload.get("namespace") or "").strip().upper()
                    code = str(payload.get("code") or "").strip().upper()
                    label = str(payload.get("label") or "").strip()
                    if not ns or not code:
                        self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "代碼類型與代碼不可為空。"})
                        return
                    code_map = upsert_code_alias(state.db_path, ns, code, label)
                    data = get_dashboard_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "code_map": code_map, "data": data})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/codemap/delete":
                try:
                    from core.db import delete_code_alias

                    ns = str(payload.get("namespace") or "").strip().upper()
                    code = str(payload.get("code") or "").strip().upper()
                    if not ns or not code:
                        self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "代碼類型與代碼不可為空。"})
                        return
                    code_map = delete_code_alias(state.db_path, ns, code)
                    data = get_dashboard_data(state.db_path)
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "code_map": code_map, "data": data})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/accounts/reorder":
                ordered_ids = payload.get("ordered_ids")
                if not isinstance(ordered_ids, list) or not all(str(x).isdigit() for x in ordered_ids):
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "ordered_ids 必須為整數陣列。"})
                    return
                try:
                    result = update_account_order(state.db_path, [int(x) for x in ordered_ids])
                    data = _enrich_dashboard_with_vault(state, get_dashboard_data(state.db_path))
                    self._send_dash_json(HTTPStatus.OK, {"ok": True, "result": result, "data": data})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/accounts/copy-number":
                acc_id = payload.get("account_id")
                if acc_id is None or not str(acc_id).isdigit():
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "缺少有效的帳戶 ID。"})
                    return
                if not state.vault_state.unlocked:
                    self._send_dash_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"ok": False, "error": "請先前往「憑證管理」頁籤解鎖保險箱後，再複製完整卡號／帳號。"},
                    )
                    return
                data = get_dashboard_data(state.db_path)
                target = next((a for a in data.get("accounts", []) if int(a["id"]) == int(acc_id)), None)
                if not target:
                    self._send_dash_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到指定帳戶。"})
                    return
                full_number = _match_vault_number(state, target)
                if not full_number:
                    self._send_dash_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error": "保險箱中尚未找到對應的完整卡號／帳號，請確認已於憑證管理登錄。"},
                    )
                    return
                self._send_dash_json(HTTPStatus.OK, {"ok": True, "full_number": full_number})
                return

            if parsed.path == "/api/securities/sync":
                if not state.vault_state.unlocked:
                    self._send_dash_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"ok": False, "error": "請先前往「憑證管理」頁籤解鎖保險箱後，再執行永豐金證券帳務同步。"},
                    )
                    return
                key = state.vault_state.get_key()
                if key is None:
                    self._send_dash_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"ok": False, "error": "保險箱金鑰不可用，請重新解鎖。"},
                    )
                    return

                target_label = str(payload.get("account_label") or "").strip()
                begin_date = str(payload.get("begin_date") or "").strip()
                end_date = str(payload.get("end_date") or "").strip()

                labels: list[str] = []
                for inst_key, acct_label, _fld_key, _upd in state.vault_state.vault.list_entries_detailed():
                    if inst_key == "9a00" and acct_label not in labels:
                        if not target_label or acct_label == target_label:
                            labels.append(acct_label)
                if not labels:
                    self._send_dash_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error": "保險箱中尚未找到永豐金證券 (9A00) 的 API 憑證。"},
                    )
                    return

                try:
                    from crawlers.sec_9a00_sinopac import SinopacSecuritiesSync

                    results: list[dict[str, Any]] = []
                    for label in labels:
                        api_key = state.vault_state.vault.get_secret("9a00", "api_key", key, account_label=label)
                        secret_key = state.vault_state.vault.get_secret("9a00", "secret_key", key, account_label=label)
                        if not api_key or not secret_key:
                            results.append({"account_label": label, "ok": False, "error": "缺少 api_key 或 secret_key"})
                            continue
                        res = SinopacSecuritiesSync(api_key, secret_key).sync_to_db(
                            db_path=state.db_path,
                            account_label=label,
                            begin_date=begin_date,
                            end_date=end_date,
                        )
                        results.append({"account_label": label, "ok": True, **res})
                    securities = get_securities_data(state.db_path)
                    data = _enrich_dashboard_with_vault(state, get_dashboard_data(state.db_path))
                    self._send_dash_json(
                        HTTPStatus.OK,
                        {"ok": True, "results": results, "securities": securities, "data": data},
                    )
                except RuntimeError as exc:
                    self._send_dash_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_dash_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            self._send_dash_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到 API"})

    return DashboardHandler


def run_server(
    db_path: str | Path = DEFAULT_DB_PATH,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
) -> None:
    from core.db import is_test_db_path, is_test_mode

    resolved_db = Path(db_path)
    state = _DashboardState(resolved_db)
    server = ThreadingHTTPServer((host, port), _make_handler(state))
    url = f"http://{host}:{port}/"
    if is_test_mode() or is_test_db_path(resolved_db):
        print(f"[TEST MODE] 測試模式已啟用！資料庫：{resolved_db}（不會異動正式資料）")
    print(f"交易紀錄管理伺服器已啟動：{url}")
    print("（僅綁定本機 127.0.0.1；按 Ctrl+C 可結束並清除記憶體金鑰）")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止交易紀錄管理伺服器。")
    finally:
        state.vault_state.clear()
        server.server_close()


# 網頁伺服器一律由 main.py 啟動（--web / --web-test），不再於此模組獨立開啟。
