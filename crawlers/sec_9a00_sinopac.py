"""永豐金證券 Shioaji 純帳務同步模組（Read-Only Query Only）。

安全不變量：
- 本模組嚴格為純查詢用途，永不呼叫 activate_ca、place_order、update_order 或 cancel_order。
- 永不在終端機或日誌輸出 API Key、Secret Key 或完整身分證字號／帳號。

使用方式：
    py -3.14 -m crawlers.sec_9a00_sinopac
"""

from __future__ import annotations

import getpass
import hashlib
import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from core.db import (
    DEFAULT_DB_PATH,
    ensure_securities_account,
    get_connection,
    init_db,
    insert_securities_profit_loss,
    insert_securities_trades,
    log_sync,
    update_sync_log,
    upsert_securities_positions,
    upsert_securities_settlements,
    upsert_stock_names,
)
from core.institutions import get_institution
from core.vault import DEFAULT_VAULT_PATH, EncryptedVault

SINOPAC_INST_CODE = "9A00"
_SINOPAC_INST_DEF = get_institution(SINOPAC_INST_CODE)
SINOPAC_INST_NAME = _SINOPAC_INST_DEF.name if _SINOPAC_INST_DEF else "永豐金證券"


def _mask_account_no(raw: str) -> str:
    compact = (raw or "").strip().replace(" ", "").replace("-", "")
    if len(compact) > 4:
        return f"****{compact[-4:]}"
    return "****" if not compact else f"****{compact}"


def _to_decimal_str(val: Any) -> str:
    if val is None or val == "":
        return "0"
    try:
        return str(Decimal(str(val)))
    except Exception:
        return "0"


def _profit_loss_dedup_hash(account_no: str, item: dict[str, Any]) -> str:
    payload = "|".join(
        [
            SINOPAC_INST_CODE,
            account_no,
            str(item.get("trade_date") or ""),
            str(item.get("code") or ""),
            str(item.get("seqno") or ""),
            str(item.get("dseq") or ""),
            str(item.get("quantity") or ""),
            str(item.get("price") or ""),
            str(item.get("pnl") or ""),
            str(item.get("cond") or ""),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _pick_field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    val = getattr(obj, key, None)
    if val is not None:
        return val
    try:
        return obj[key]
    except Exception:
        return default


def _is_stock_account(acct: Any) -> bool:
    if acct is None:
        return False
    acct_type = getattr(acct, "account_type", "")
    acct_type_str = str(getattr(acct_type, "value", acct_type) or "").strip().upper()
    if acct_type_str == "S":
        return True
    return type(acct).__name__ == "StockAccount"


def _lookup_stock_names(api: Any, codes: set[str]) -> dict[str, str]:
    """透過 Shioaji 合約檔查詢股票代號對應中文名稱（失敗時略過，不影響帳務同步）。"""
    mapping: dict[str, str] = {}
    if not codes:
        return mapping
    for code in sorted(codes):
        clean_code = str(code or "").strip()
        if not clean_code:
            continue
        name = ""
        contract = None
        try:
            contracts_obj = getattr(api, "Contracts", None)
            stocks = getattr(contracts_obj, "Stocks", None) if contracts_obj is not None else None
            if stocks is not None:
                try:
                    contract = stocks[clean_code]
                except Exception:
                    contract = None
                if contract is not None:
                    name = str(getattr(contract, "name", "") or "").strip()
        except Exception:
            contract = None

        if not name:
            try:
                lower_contracts = getattr(api, "contracts", None)
                if lower_contracts is not None:
                    if contract is None and callable(getattr(lower_contracts, "get", None)):
                        contract = lower_contracts.get(clean_code)
                    info_fn = getattr(lower_contracts, "info", None)
                    if contract is not None and callable(info_fn):
                        info_obj = info_fn(contract)
                        name = str(getattr(info_obj, "name", "") or "").strip()
            except Exception:
                pass

        if name and name != clean_code:
            mapping[clean_code] = name
    return mapping


class SinopacSecuritiesSync:
    """永豐金證券純帳務唯讀同步器（支援多台股帳戶，不使用 CA 憑證，不具備下單功能）。"""

    def __init__(self, api_key: str, secret_key: str, simulation: bool = False) -> None:
        self._api_key = (api_key or "").strip()
        self._secret_key = (secret_key or "").strip()
        self.simulation = bool(simulation)
        if not self._api_key or not self._secret_key:
            raise ValueError("缺少永豐金證券 Shioaji API Key 或 Secret Key。")

    def _fetch_single_stock_account(
        self,
        api: Any,
        unit_enum: Any,
        stock_acct: Any,
        masked_acct: str,
        begin_date: str,
        end_date: str,
    ) -> dict[str, Any]:
        broker_id = str(getattr(stock_acct, "broker_id", "") or SINOPAC_INST_CODE)

        # 切換預設帳戶以便 account_balance() 對應目前帳戶
        set_default = getattr(api, "set_default_account", None)
        if callable(set_default):
            try:
                set_default(stock_acct)
            except Exception:
                pass

        # 1. 交割戶餘額（明確傳入 account=stock_acct，避免多個帳戶讀到同一預設帳戶餘額）
        balance_val: Decimal | None = None
        try:
            try:
                bal_obj = api.account_balance(account=stock_acct)
            except TypeError:
                bal_obj = api.account_balance()
            raw_bal = getattr(bal_obj, "acc_balance", None)
            if raw_bal is not None:
                balance_val = Decimal(str(raw_bal))
        except Exception:
            balance_val = None

        # 2. 即時庫存（以股計 unit=Unit.Share，避免漏算零股部位）
        raw_positions = api.list_positions(stock_acct, unit=unit_enum.Share) or []
        positions: list[dict[str, Any]] = []
        for p in raw_positions:
            direction_obj = getattr(p, "direction", "Buy")
            cond_obj = getattr(p, "cond", "Cash")
            positions.append(
                {
                    "code": str(getattr(p, "code", "") or ""),
                    "direction": str(getattr(direction_obj, "value", direction_obj)),
                    "quantity_shares": int(getattr(p, "quantity", 0) or 0),
                    "avg_price": _to_decimal_str(getattr(p, "price", 0)),
                    "last_price": _to_decimal_str(getattr(p, "last_price", 0)),
                    "pnl": _to_decimal_str(getattr(p, "pnl", 0)),
                    "yd_quantity": int(getattr(p, "yd_quantity", 0) or 0),
                    "cond": str(getattr(cond_obj, "value", cond_obj)),
                }
            )

        # 3. 交割款（T+0 / T+1 / T+2）
        settlements: list[dict[str, Any]] = []
        raw_settlements = api.list_settlements(stock_acct)
        if isinstance(raw_settlements, (list, tuple)):
            settle_items = list(raw_settlements)
        elif raw_settlements is None:
            settle_items = []
        else:
            settle_items = [raw_settlements]

        for s in settle_items:
            for slot, day_attr, money_attr in (
                ("T+0", "t_day", "t_money"),
                ("T+1", "t1_day", "t1_money"),
                ("T+2", "t2_day", "t2_money"),
            ):
                day_val = str(_pick_field(s, day_attr, "") or "").strip()
                if day_val:
                    settlements.append(
                        {
                            "settle_day": day_val,
                            "amount": _to_decimal_str(_pick_field(s, money_attr, 0)),
                            "slot": slot,
                        }
                    )

        # 4. 已實現損益與明細
        profit_loss: list[dict[str, Any]] = []
        pl_items = api.list_profit_loss(stock_acct, begin_date=begin_date, end_date=end_date) or []
        for pl in pl_items:
            fee_sum = Decimal("0")
            tax_sum = Decimal("0")
            cost_sum = Decimal("0")
            pl_id = getattr(pl, "id", None)
            if pl_id is not None:
                try:
                    details = api.list_profit_loss_detail(stock_acct, detail_id=int(pl_id)) or []
                    for d in details:
                        fee_sum += Decimal(str(getattr(d, "fee", 0) or 0))
                        tax_sum += Decimal(str(getattr(d, "tax", 0) or 0))
                        cost_sum += Decimal(str(getattr(d, "cost", 0) or 0))
                except Exception:
                    pass

            row = {
                "trade_date": str(getattr(pl, "date", "") or ""),
                "code": str(getattr(pl, "code", "") or ""),
                "seqno": str(getattr(pl, "seqno", "") or ""),
                "dseq": str(getattr(pl, "dseq", "") or ""),
                "quantity": int(getattr(pl, "quantity", 0) or 0),
                "price": _to_decimal_str(getattr(pl, "price", 0)),
                "pnl": _to_decimal_str(getattr(pl, "pnl", 0)),
                "pr_ratio": _to_decimal_str(getattr(pl, "pr_ratio", 0)),
                "cond": str(getattr(pl, "cond", "Cash") or "Cash"),
                "fee": str(fee_sum),
                "tax": str(tax_sum),
                "cost": str(cost_sum),
            }
            row["dedup_hash"] = _profit_loss_dedup_hash(masked_acct, row)
            row["raw_json"] = json.dumps(row, ensure_ascii=False, default=str)
            profit_loss.append(row)

        # 5. 持股總市值（證券戶餘額口徑；交割戶現金餘額交由銀行端同步）
        market_value = Decimal("0")
        for p in positions:
            try:
                market_value += Decimal(str(p.get("last_price") or "0")) * Decimal(
                    int(p.get("quantity_shares") or 0)
                )
            except Exception:
                pass

        # 6. 當日買進／賣出成交紀錄（供與交割款對照；嚴格唯讀，絕不下單／改單／刪單）
        trades: list[dict[str, Any]] = []
        target_acct_id = str(getattr(stock_acct, "account_id", "") or "").strip()
        try:
            update_status_fn = getattr(api, "update_status", None)
            if callable(update_status_fn):
                update_status_fn(stock_acct)
            raw_trades = api.list_trades() or []
        except Exception:
            raw_trades = []

        for tr in raw_trades:
            order = getattr(tr, "order", None)
            contract = getattr(tr, "contract", None)
            status = getattr(tr, "status", None)
            order_acct = getattr(order, "account", None) if order is not None else None
            if order_acct is not None and target_acct_id:
                oa_id = str(getattr(order_acct, "account_id", "") or "").strip()
                oa_broker = str(getattr(order_acct, "broker_id", "") or "").strip()
                if oa_id and oa_id != target_acct_id:
                    continue
                if oa_broker and broker_id and oa_broker != broker_id:
                    continue

            code = str(getattr(contract, "code", "") or "").strip()
            if not code:
                continue
            action_obj = getattr(order, "action", "") if order is not None else ""
            action = str(getattr(action_obj, "value", action_obj) or "").split(".")[-1].strip()
            order_no = str(getattr(order, "ordno", "") or "").strip()
            order_type_obj = getattr(order, "order_type", "") if order is not None else ""
            order_type = str(getattr(order_type_obj, "value", order_type_obj) or "").split(".")[-1].strip()
            order_lot_obj = getattr(order, "order_lot", "Common") if order is not None else "Common"
            order_lot = str(getattr(order_lot_obj, "value", order_lot_obj) or "Common").split(".")[-1].strip()
            cond_obj = getattr(order, "order_cond", "Cash") if order is not None else "Cash"
            cond = str(getattr(cond_obj, "value", cond_obj) or "Cash").split(".")[-1].strip()

            deals = getattr(status, "deals", None) or []
            for d in deals:
                deal_seq = str(getattr(d, "seq", "") or "").strip()
                deal_price = _to_decimal_str(getattr(d, "price", 0))
                raw_qty = int(getattr(d, "quantity", 0) or 0)
                if raw_qty <= 0:
                    continue
                qty_shares = raw_qty if order_lot in ("Odd", "IntradayOdd") else raw_qty * 1000
                deal_dt_obj = getattr(d, "datetime", None)
                if deal_dt_obj is not None:
                    trade_dt = deal_dt_obj.strftime("%Y-%m-%d %H:%M:%S")
                    trade_date = deal_dt_obj.strftime("%Y-%m-%d")
                else:
                    ts = getattr(d, "ts", None)
                    if ts:
                        dt = datetime.fromtimestamp(float(ts))
                        trade_dt = dt.strftime("%Y-%m-%d %H:%M:%S")
                        trade_date = dt.strftime("%Y-%m-%d")
                    else:
                        trade_dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        trade_date = datetime.now().strftime("%Y-%m-%d")
                try:
                    amount_val = Decimal(deal_price) * Decimal(qty_shares)
                except Exception:
                    amount_val = Decimal("0")
                signed_amount = -amount_val if action == "Buy" else amount_val

                dedup_payload = "|".join(
                    [SINOPAC_INST_CODE, masked_acct, trade_date, code, action, order_no, deal_seq, str(qty_shares), deal_price]
                )
                row = {
                    "trade_date": trade_date,
                    "trade_datetime": trade_dt,
                    "code": code,
                    "action": action,
                    "quantity_shares": qty_shares,
                    "price": deal_price,
                    "amount": str(signed_amount),
                    "order_no": order_no,
                    "deal_seq": deal_seq,
                    "order_type": order_type,
                    "cond": cond,
                    "dedup_hash": hashlib.sha256(dedup_payload.encode("utf-8")).hexdigest(),
                }
                row["raw_json"] = json.dumps(row, ensure_ascii=False, default=str)
                trades.append(row)

        return {
            "broker_id": broker_id,
            "masked_account_no": masked_acct,
            "market_value": market_value,
            "settlement_balance": balance_val,
            "positions": positions,
            "settlements": settlements,
            "trades": trades,
            "profit_loss": profit_loss,
        }

    def fetch_all_stock_accounting(self, begin_date: str = "", end_date: str = "") -> dict[str, Any]:
        """登入 Shioaji 並讀取所有台股證券帳戶（S）的帳務資訊。"""
        try:
            import shioaji as sj
        except ImportError as exc:
            raise RuntimeError("尚未安裝 shioaji 套件，請先執行：pip install shioaji") from exc

        unit_enum = getattr(sj, "Unit", None)
        if unit_enum is None:
            from shioaji.constant import Unit as unit_enum  # type: ignore[assignment]

        if not begin_date:
            begin_date = (datetime.now() - timedelta(days=90)).strftime("%Y-%m-%d")
        if not end_date:
            end_date = datetime.now().strftime("%Y-%m-%d")

        api = sj.Shioaji(simulation=self.simulation)
        try:
            api.login(api_key=self._api_key, secret_key=self._secret_key)

            raw_accounts = []
            list_accounts_fn = getattr(api, "list_accounts", None)
            if callable(list_accounts_fn):
                raw_accounts = list(list_accounts_fn() or [])
            stock_accounts = [a for a in raw_accounts if _is_stock_account(a)]
            if not stock_accounts and getattr(api, "stock_account", None) is not None:
                stock_accounts = [api.stock_account]

            fetched_accounts: list[dict[str, Any]] = []
            skipped_accounts: list[dict[str, Any]] = []

            for acct in stock_accounts:
                broker_id = str(getattr(acct, "broker_id", "") or SINOPAC_INST_CODE).strip()
                base_masked = _mask_account_no(str(getattr(acct, "account_id", "") or ""))
                masked_acct = f"{broker_id}-{base_masked}"

                if not getattr(acct, "signed", True):
                    skipped_accounts.append(
                        {
                            "broker_id": broker_id,
                            "masked_account_no": masked_acct,
                            "reason": "尚未完成 Shioaji API 簽署開通（signed=False）",
                        }
                    )
                    continue

                try:
                    data = self._fetch_single_stock_account(
                        api=api,
                        unit_enum=unit_enum,
                        stock_acct=acct,
                        masked_acct=masked_acct,
                        begin_date=begin_date,
                        end_date=end_date,
                    )
                    fetched_accounts.append(data)
                except Exception as exc:
                    err_text = str(exc)
                    if "406" in err_text or "Account Not Acceptable" in err_text:
                        reason = "406 Account Not Acceptable（尚未開通查詢權限或未完成簽署）"
                    else:
                        reason = err_text
                    skipped_accounts.append(
                        {
                            "broker_id": broker_id,
                            "masked_account_no": masked_acct,
                            "reason": reason,
                        }
                    )

            if not fetched_accounts and skipped_accounts:
                summary = "；".join(
                    f"{s['masked_account_no']}: {s['reason']}" for s in skipped_accounts
                )
                raise RuntimeError(f"沒有可同步的台股證券帳戶：{summary}")

            codes: set[str] = set()
            for acc_data in fetched_accounts:
                for p in acc_data.get("positions") or []:
                    if p.get("code"):
                        codes.add(str(p["code"]).strip())
                for tr in acc_data.get("trades") or []:
                    if tr.get("code"):
                        codes.add(str(tr["code"]).strip())
                for pl in acc_data.get("profit_loss") or []:
                    if pl.get("code"):
                        codes.add(str(pl["code"]).strip())
            stock_names = _lookup_stock_names(api, codes)

            return {
                "accounts": fetched_accounts,
                "skipped": skipped_accounts,
                "stock_names": stock_names,
            }
        finally:
            try:
                api.logout()
            except Exception:
                pass

    def fetch_accounting(self, begin_date: str = "", end_date: str = "") -> dict[str, Any]:
        """保留單一帳戶介面，回傳第一個可同步的台股證券帳戶資料。"""
        result = self.fetch_all_stock_accounting(begin_date=begin_date, end_date=end_date)
        accounts = result.get("accounts") or []
        if not accounts:
            raise RuntimeError("找不到可同步的永豐金台股證券帳戶。")
        return accounts[0]

    def sync_to_db(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        account_label: str = "default",
        begin_date: str = "",
        end_date: str = "",
    ) -> dict[str, Any]:
        """讀取所有永豐金台股證券帳戶帳務並寫入 SQLite。"""
        init_db(db_path)
        batch = self.fetch_all_stock_accounting(begin_date=begin_date, end_date=end_date)
        accounts_data = batch["accounts"]
        skipped_accounts = batch["skipped"]
        stock_names = batch.get("stock_names") or {}

        synced_accounts: list[dict[str, Any]] = []
        total_pos = 0
        total_settle = 0
        total_trades_inserted = 0
        total_trades_skipped = 0
        total_pl_inserted = 0
        total_pl_skipped = 0

        with get_connection(db_path) as conn:
            if stock_names:
                upsert_stock_names(conn, stock_names)
            multi = len(accounts_data) > 1
            for payload in accounts_data:
                masked_no = payload["masked_account_no"]
                if multi:
                    if account_label and account_label not in ("default", "env"):
                        alias = f"{SINOPAC_INST_NAME} ({account_label} · {masked_no})"
                    else:
                        alias = f"{SINOPAC_INST_NAME} ({masked_no})"
                else:
                    alias = (
                        f"{SINOPAC_INST_NAME} ({account_label})"
                        if account_label and account_label not in ("default", "env")
                        else f"{SINOPAC_INST_NAME} (證券帳戶)"
                    )

                account_id = ensure_securities_account(
                    conn,
                    inst_code=SINOPAC_INST_CODE,
                    inst_name=SINOPAC_INST_NAME,
                    masked_no=masked_no,
                    alias=alias,
                )
                # 證券戶餘額以持股總市值表示；交割戶現金餘額由銀行同步端表示
                market_value = payload.get("market_value")
                sync_log_id = log_sync(
                    conn,
                    account_id,
                    SINOPAC_INST_NAME,
                    "running",
                    message=f"帳號 {masked_no} 同步中",
                )
                pos_count = upsert_securities_positions(
                    conn,
                    account_id,
                    payload["positions"],
                    latest_balance=market_value,
                    sync_log_id=sync_log_id,
                )
                settle_count = upsert_securities_settlements(
                    conn, account_id, payload["settlements"], sync_log_id=sync_log_id
                )
                trades_inserted, trades_skipped = insert_securities_trades(
                    conn, account_id, payload.get("trades", []), sync_log_id=sync_log_id
                )
                pl_inserted, pl_skipped = insert_securities_profit_loss(
                    conn, account_id, payload["profit_loss"], sync_log_id=sync_log_id
                )
                update_sync_log(
                    conn,
                    sync_log_id,
                    status="success",
                    inserted_count=trades_inserted + pl_inserted,
                    skipped_count=trades_skipped + pl_skipped,
                    message=(
                        f"帳號 {masked_no}：持股 {pos_count} 檔（總市值 {market_value}）、"
                        f"交割款 {settle_count} 筆、成交新增 {trades_inserted} 筆、損益新增 {pl_inserted} 筆"
                    ),
                )
                total_pos += pos_count
                total_settle += settle_count
                total_trades_inserted += trades_inserted
                total_trades_skipped += trades_skipped
                total_pl_inserted += pl_inserted
                total_pl_skipped += pl_skipped
                synced_accounts.append(
                    {
                        "account_id": account_id,
                        "broker_id": payload["broker_id"],
                        "masked_account_no": masked_no,
                        "balance": None if market_value is None else str(market_value),
                        "market_value": None if market_value is None else str(market_value),
                        "positions_count": pos_count,
                        "settlements_count": settle_count,
                        "trades_inserted": trades_inserted,
                        "trades_skipped": trades_skipped,
                        "profit_loss_inserted": pl_inserted,
                        "profit_loss_skipped": pl_skipped,
                    }
                )

        first = synced_accounts[0] if synced_accounts else {}
        return {
            "account_id": first.get("account_id"),
            "masked_account_no": first.get("masked_account_no", ""),
            "balance": first.get("balance"),
            "market_value": first.get("market_value"),
            "accounts_count": len(synced_accounts),
            "synced_accounts": synced_accounts,
            "skipped_accounts": skipped_accounts,
            "positions_count": total_pos,
            "settlements_count": total_settle,
            "trades_inserted": total_trades_inserted,
            "trades_skipped": total_trades_skipped,
            "profit_loss_inserted": total_pl_inserted,
            "profit_loss_skipped": total_pl_skipped,
        }


def run_cli() -> None:
    vault_path = Path(DEFAULT_VAULT_PATH)
    if not vault_path.exists():
        raise SystemExit("找不到 data/vault.db，請先啟動網頁介面建立保險箱並匯入永豐金證券 API Key。")
    vault = EncryptedVault(vault_path)
    master_pw = getpass.getpass("請輸入憑證保險箱主密碼：")
    key = vault.unlock(master_pw)

    labels: list[str] = []
    for inst, acct, _fld, _upd in vault.list_entries_detailed():
        if inst == "9a00" and acct not in labels:
            labels.append(acct)
    if not labels:
        raise SystemExit("保險箱中尚未找到 9A00 永豐金證券憑證。")

    for label in labels:
        api_key = vault.get_secret("9a00", "api_key", key, account_label=label)
        secret_key = vault.get_secret("9a00", "secret_key", key, account_label=label)
        if not api_key or not secret_key:
            print(f"略過 [{label}]：尚未設定 api_key / secret_key。")
            continue
        print(f"開始同步永豐金證券 [{label}]（所有台股帳戶 · 純帳務唯讀）...")
        res = SinopacSecuritiesSync(api_key, secret_key).sync_to_db(
            db_path=DEFAULT_DB_PATH,
            account_label=label,
        )
        for item in res.get("synced_accounts", []):
            print(
                f"完成：帳號 {item['masked_account_no']} · 總市值 {item.get('market_value', '—')} · "
                f"庫存 {item['positions_count']} 檔 · 交割款 {item['settlements_count']} 筆 · "
                f"成交新增 {item['trades_inserted']} 筆 · 損益新增 {item['profit_loss_inserted']} 筆"
            )
        for skip in res.get("skipped_accounts", []):
            print(f"略過帳號 {skip['masked_account_no']}：{skip['reason']}")


if __name__ == "__main__":
    run_cli()
