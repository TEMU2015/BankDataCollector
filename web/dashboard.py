"""產生本機離線同步結果總覽 HTML 儀表板（零外部依賴）。

HTML、CSS、JS 已分離至 `web/templates/dashboard.html`、`web/static/dashboard.css`、
`web/static/dashboard.js` 便於維護；輸出 `output/sync_report.html` 時仍會內嵌樣式與腳本，
確保離線直接開啟也能正常顯示。若透過 `web.dashboard_server` 開啟，則可手動編輯
商店／摘要／交易類別並將異動與稽核歷程持久化至 SQLite。
"""

from __future__ import annotations

import html
import json
import math
import webbrowser
from decimal import Decimal
from pathlib import Path
from typing import Any

from core.categories import CAT_UNCATEGORIZED
from core.db import DEFAULT_DB_PATH, get_dashboard_data

DEFAULT_REPORT_PATH = Path("output") / "sync_report.html"
_WEB_DIR = Path(__file__).resolve().parent
_TEMPLATE_PATH = _WEB_DIR / "templates" / "dashboard.html"
_CSS_PATH = _WEB_DIR / "static" / "dashboard.css"
_JS_PATH = _WEB_DIR / "static" / "dashboard.js"

PALETTE = [
    "#2563EB",
    "#10B981",
    "#F59E0B",
    "#EF4444",
    "#8B5CF6",
    "#06B6D4",
    "#64748B",
]


def _fmt_twd(value: str | float | Decimal) -> str:
    num = Decimal(str(value))
    return f"NT$ {num:,.0f}"


def _build_donut_svg(category_totals: list[dict[str, Any]], total_expense: float) -> str:
    if not category_totals or total_expense <= 0:
        return '<div class="empty-chart">尚無消費分類資料</div>'

    size = 180
    cx = cy = size / 2
    radius = 66
    circumference = 2 * math.pi * radius
    offset = 0.0
    circles = []

    for idx, item in enumerate(category_totals):
        ratio = item["amount"] / total_expense
        dash = ratio * circumference
        color = PALETTE[idx % len(PALETTE)]
        circles.append(
            f'<circle cx="{cx}" cy="{cy}" r="{radius}" fill="none" '
            f'stroke="{color}" stroke-width="24" '
            f'stroke-dasharray="{dash:.2f} {circumference:.2f}" '
            f'stroke-dashoffset="{-offset:.2f}" '
            f'transform="rotate(-90 {cx} {cy})" />'
        )
        offset += dash

    legend_rows = []
    for idx, item in enumerate(category_totals):
        pct = item["amount"] / total_expense * 100
        color = PALETTE[idx % len(PALETTE)]
        legend_rows.append(
            f'<div class="legend-item">'
            f'<span class="dot" style="background:{color}"></span>'
            f'<span class="legend-name">{html.escape(item["category"])}</span>'
            f'<span class="legend-pct">{pct:.1f}%</span>'
            f'</div>'
        )

    return (
        f'<div class="donut-wrap">'
        f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}">'
        f'<circle cx="{cx}" cy="{cy}" r="{radius}" fill="none" stroke="#E2E8F0" stroke-width="24" />'
        f'{"".join(circles)}'
        f'<text x="{cx}" y="{cy - 6}" text-anchor="middle" class="donut-label">累積消費</text>'
        f'<text x="{cx}" y="{cy + 14}" text-anchor="middle" class="donut-value">NT$ {total_expense:,.0f}</text>'
        f'</svg>'
        f'<div class="legend">{"".join(legend_rows)}</div>'
        f'</div>'
    )


def _status_badge(status: str) -> str:
    if status == "success":
        return '<span class="badge ok">成功</span>'
    if status == "pending_captcha":
        return '<span class="badge warn">需輸入驗證碼</span>'
    if status == "empty":
        return '<span class="badge neutral">無新明細</span>'
    return '<span class="badge err">失敗</span>'


def render_dashboard_html(
    data: dict[str, Any],
    editable: bool = False,
    csrf_token: str = "",
    active_page: str = "overview",
    selected_account_id: int | None = None,
) -> str:
    last_synced = html.escape(str(data["last_synced_at"]).replace("T", " "))
    total_balance = _fmt_twd(data["total_balance"])
    total_expense = _fmt_twd(data["total_expense"])
    total_topup = _fmt_twd(data["total_topup"])
    merged_count = int(data.get("tx_count", len(data.get("transactions", []))))
    raw_count = int(data.get("raw_tx_count", merged_count))
    uncat_count = int(data["uncategorized_count"])

    donut_svg = _build_donut_svg(data["category_totals"], float(data["total_expense"]))

    sync_rows = []
    for log in data["sync_logs"][:8]:
        sync_rows.append(
            f"<tr>"
            f"<td>{html.escape(log['institution_name'])}</td>"
            f"<td>{_status_badge(log['status'])}</td>"
            f"<td>新增 {log['inserted_count']} 筆 · 略過 {log['skipped_count']} 筆</td>"
            f"<td class='muted'>{html.escape(log['synced_at'].replace('T', ' '))}</td>"
            f"</tr>"
        )
    if not sync_rows:
        sync_rows.append(
            "<tr><td colspan='4' class='empty-row'>尚未有任何同步紀錄</td></tr>"
        )

    alert_items = []
    if uncat_count > 0:
        sample = "、".join(html.escape(m) for m in data["uncategorized_merchants"][:3])
        alert_items.append(
            f'<div class="alert warn"><strong>待確認分類：{uncat_count} 家新商店</strong>'
            f'<div>例如：{sample}</div></div>'
        )
    else:
        alert_items.append(
            '<div class="alert ok"><strong>所有商店已完成分類</strong>'
            '<div>目前沒有待人工核對的新商家。</div></div>'
        )

    if any(log["status"] == "pending_captcha" for log in data["sync_logs"][:3]):
        alert_items.append(
            '<div class="alert info"><strong>驗證碼人工確認提醒</strong>'
            '<div>需由本人於瀏覽器手動輸入驗證碼後完成同步。</div></div>'
        )

    mode_msg = (
        "已開啟本機編輯模式：可修改商店、摘要與交易類別；金額與餘額唯讀，原始同步紀錄永久保留。"
        if editable
        else "目前為離線檢視模式：若需手動編輯並寫回資料庫，請執行 py -3.14 -m web.dashboard_server。"
    )
    alert_items.append(
        f'<div class="alert neutral"><strong>本機隱私與稽核保護</strong>'
        f'<div>{html.escape(mode_msg)}</div></div>'
    )

    categories = sorted(
        {tx["category"] for tx in data["transactions"]}
        | set(data.get("all_categories", []))
    )
    category_options = ['<option value="">全部分類</option>'] + [
        f'<option value="{html.escape(c)}">{html.escape(c)}</option>' for c in categories
    ]

    css = _CSS_PATH.read_text(encoding="utf-8")
    js = _JS_PATH.read_text(encoding="utf-8")
    dash_payload = json.dumps(
        {
            "accounts": data.get("accounts", []),
            "transactions": data["transactions"],
            "merged_transactions": data.get("merged_transactions", data["transactions"]),
            "all_categories": categories,
            "builtin_rules": data.get("builtin_rules", []),
            "custom_rules": data.get("custom_rules", []),
            "securities": data.get(
                "securities",
                {"accounts": [], "positions": [], "settlements": [], "trades": [], "profit_loss": []},
            ),
            "bank": data.get("bank", {"accounts": [], "aliases": [], "transactions": []}),
            "banks_config": data.get("banks_config", {"banks": [], "institution_short_names": {}}),
            "e_payments_config": data.get("e_payments_config", {"providers": []}),
            "category_groups": data.get("category_groups", {}),
            "code_map": data.get("code_map", {}),
            "uncategorized_label": CAT_UNCATEGORIZED,
            "can_undo_trip_link": bool(data.get("can_undo_trip_link")),
            "last_trip_action": data.get("last_trip_action"),
            "editable": editable,
            "csrf_token": csrf_token,
            "active_page": active_page,
            "selected_account_id": selected_account_id,
        },
        ensure_ascii=False,
    )

    template = _TEMPLATE_PATH.read_text(encoding="utf-8")
    replacements = {
        "{{LAST_SYNCED}}": last_synced,
        "{{TOTAL_BALANCE}}": total_balance,
        "{{TOTAL_EXPENSE}}": total_expense,
        "{{TOTAL_TOPUP}}": total_topup,
        "{{TX_COUNT}}": str(merged_count),
        "{{RAW_TX_COUNT}}": str(raw_count),
        "{{UNCAT_COUNT}}": str(uncat_count),
        "{{MODE_BADGE}}": "可編輯模式（127.0.0.1）" if editable else "本機離線資料庫（SQLite）",
        "<!--SYNC_ROWS-->": "".join(sync_rows),
        "<!--DONUT_SVG-->": donut_svg,
        "<!--ALERT_ITEMS-->": "".join(alert_items),
        "<!--CATEGORY_OPTIONS-->": "".join(category_options),
        "/*DASHBOARD_CSS*/": css,
        '{"transactions":[],"merged_transactions":[],"all_categories":[],"uncategorized_label":"","editable":false,"csrf_token":""}': dash_payload,
        "/*DASHBOARD_JS*/": js,
    }
    output = template
    for token, value in replacements.items():
        output = output.replace(token, value)
    return output


def generate_report(
    db_path: str | Path = DEFAULT_DB_PATH,
    output_path: str | Path = DEFAULT_REPORT_PATH,
    open_browser: bool = False,
) -> Path:
    """從 SQLite 讀取資料並輸出本機 HTML 總覽報表。"""
    data = get_dashboard_data(db_path)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_dashboard_html(data), encoding="utf-8")
    if open_browser:
        webbrowser.open(out.resolve().as_uri())
    return out


# 網頁介面一律由 main.py 啟動，不在此模組直接開啟瀏覽器。
