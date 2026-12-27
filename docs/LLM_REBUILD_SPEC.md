# BankDataCollector — LLM Reconstruction Specification

> Last updated: 2026-12-27 (UTC+8)

This document is a self-contained technical blueprint enabling any LLM to rebuild an equivalent `BankDataCollector` system without prior conversation history.

## 1. Architecture & Repository Layout

Status legend used in this spec: **`[Implemented]`** = active in current codebase, **`[Deferred]`** = intentionally paused/not yet enabled, **`[Planned]`** = user requirement not yet implemented.

- **Runtime**: Python 3.14+ (`.venv`), SQLite 3, Selenium (read-only scraping), Tkinter (`CaptchaDialog` — **`[Implemented]`** manual captcha fallback/input; CNN captcha recognition & auto-fill e.g. for `icash` is **`[Planned]`**), AES-256-GCM local vault, single-file-rendered HTTP dashboard (`web/dashboard_server.py`).
- **Directories**:
  - `config/`: `banks.json` (37 banks: `code`, `name`, `short_name`, `typical_length`, `note` + `institution_short_names`), `categories.json` (`uncategorized`, `groups`, `merchant_rules` — single source of truth for `core/categories.py`), `e_payments.json` (`387` LINE Pay Money separated from `391` iPASS MONEY, `388`-`397` dedicated e-payment providers, `808` E.SUN keyword-only matching).
  - `core/`: `config_store.py` (loads `config/*.json` seeds including `get_e_payments_config()`), `categories.py` (category constants & loader reading `config/categories.json`), `code_resolver.py` (regex detection & resolution using SQLite `code_aliases`), `db.py` (SQLite schema, currency-aware `account_key_hash`, `code_aliases`, `categories.group_name`, override/history persistence, `get_dashboard_data()` with `institution_code`, `get_bank_data(extra_own_aliases)` with automatic own-account counterparty matching), `migrations.py` (centralized `PRAGMA user_version` runner, currently **`SCHEMA_VERSION = 6`**, auto-backup & downgrade guard), `institutions.py` (single source for bank/securities/e-ticket names & codes), `normalizer.py`, `transit.py`, `vault.py` (includes `save_synced_bank_account_no()` for encrypted full bank account numbers under `{base}::{CUR}::{tail}_{short_hash}`).
  - `crawlers/`: `captcha_dialog.py`, `ipass_crawler.py`, `easycard_crawler.py`, `icash_crawler.py`, `bank_700_post_office.py`, `bank_054_ktb.py` (supports `--manual` multi-range query mode and `--month` warning), `bank_103_skbank.py` (Shin Kong Bank `103`, `_same_account_token()` memo omission, `_parse_agent_bank()` does NOT auto-assign bank code `103` for pure 4-digit agent codes), `sec_9a00_sinopac.py`. All 3 bank crawlers (`054`, `103`, `700`) pass `vault` and `vault_key` into `sync_to_db()` in both `main.py` and standalone CLI runs.
  - `main.py`: creates one shared Chrome WebDriver across banks and e-tickets using `driver.switch_to.new_window("tab")`, closes the previous tab immediately after opening the next, and calls `driver.quit()` immediately in `finally`. Supports `--sync`, `--sync-test` / `--test`, `--web`, `--web-test` and a 4-item interactive menu. Restricts web server launch to `main.py`.
  - `web/`: `dashboard.py` (passes `banks_config`, `category_groups`, `code_map`, `e_payments_config` in HTML payload), `dashboard_server.py` (`127.0.0.1:8766` prod / `8767` test; `Host` header check, unlock cooldown, idle lock, skips internal `::` vault labels when syncing aliases, `_match_vault_entry()` prioritizes `institution_code`, injects decrypted full account numbers into dashboard & bank counterparty resolution after unlock), `vault_server.py` (`_serialize_accounts()` hides internal `::` synced `account_no` entries), `templates/dashboard.html` (global `#vaultLoginGate`, split `/rules` and `/naming` with `#namingTabOwn`, standalone `/own-accounts` route removed while retaining `GET /api/own-accounts`, inline `#bankInlineAliasBox` in `#bankTxDetailModal`, renamed `交易對象` / `備註／附言` headers), `static/dashboard.css` (`.account-inst-group`, `.inst-invert-badge.skbank { background: #C8102E; }`, `body.login-locked`), `static/dashboard.js` (`isEPaymentBankTx()`, `stripTransitListTags()`, deduped `partySubLines`, conditional `actual_merchant`/`actual_branch` inputs, `.bank-combo` searchable dropdowns, own-accounts sorting by `(bank_code, account_no/pattern)` & inline `renameSyncedOwnAccount()`, `confirm()` on deletions, `X-CSRF-Token` on own-account save, `toggleBankAliasPanel()` redirecting to `"naming"`).
  - `tests/`: pytest suite covering config single source, `code_aliases`, DB indexes/FKs, post office parser, `test_skbank_parser.py` (Shin Kong `103` parser & 4-digit agent code rule), eticket parsers, normalizer, transit, vault, and security checks.
  - `tools/`: `test_env.py`, `seed_fixtures.py`, `delete_sync.py`, `merge_duplicate_accounts.py`.
  - `docs/`: `DATABASE_SCHEMA.md`, `FEATURES.md`, `LLM_REBUILD_SPEC.md`.
  - **Gitignored (`.gitignore`)**: `*__pycache__`, `.env`, `.venv`, `.vscode`, `*.pyc`, `captcha.png`, `data/`, `output/`, `HANDOFF.md`, `shioaji.log`, `chromedriver-win64/`.

### Crawler Naming Policy
- Target rule: name crawlers by numeric institution code + English name (e.g., Post Office `700`, Shin Kong `103`, Sinopac Securities `9A00`). E-tickets without numeric bank codes keep `ipass`, `easycard`, `icash`.
- **Python import constraint**: module filenames starting with digits (e.g., `700_post_office.py`) raise `SyntaxError` on `from crawlers.700_post_office import ...`. Use a valid Python identifier prefix/suffix such as `bank_700_post_office.py` or `post_office_700.py` and update all imports (`tools/seed_fixtures.py`).

## 2. Database Schema Contract (SQLite)

- DB paths: `data/bank_collector.db` (prod), `data/bank_collector_test.db` (test when `BDC_TEST_MODE=1` or `--test`), backups in `data/backups/`.
- Schema version: **`SCHEMA_VERSION = 6`** (`core/migrations.py` with auto-backup before upgrading existing DBs and downgrade `RuntimeError` guard). See `docs/DATABASE_SCHEMA.md` for full ER diagram & FK constraints.
  - **v5**: added `is_own_account`, `source_account_id`, `default_category` to `bank_counterparty_aliases`.
  - **v6**: `_migrate_v6_account_unique_by_hash()` rebuilds `accounts` to **drop** `UNIQUE(institution_id, account_type, masked_no)` and replaces `idx_accounts_key_hash_unique` with `(institution_id, account_type, currency, account_key_hash) WHERE account_key_hash IS NOT NULL AND account_key_hash != ''`.
- Core tables (all 6 sync tables include `sync_log_id INTEGER REFERENCES sync_logs(id) ON DELETE SET NULL`):
  1. `institutions`, `accounts` (with `alias`, `masked_no`, `last_balance`, `currency`, `account_key_hash` = `SHA-256("{CODE}|{digits}")` for empty/`TWD` or `SHA-256("{CODE}|{digits}|{CURRENCY}")` for non-`TWD`; `ensure_bank_account()` / `ensure_securities_account()` do NOT fall back to `masked_no` when `key_hash` is set). Full bank account numbers are encrypted in `data/vault.db`.
  2. `categories` (`id`, `name UNIQUE`, `group_name TEXT NOT NULL DEFAULT 'expense'`) — seeded from `config/categories.json` (`expense`, `income`, `transfer`).
  3. `code_aliases` (`namespace`, `code`, `label`, `note`, `updated_at`, `PRIMARY KEY (namespace, code)`) — unified store for `YOUBIKE`, `MCDONALDS`, `BUS`, `CONVENIENCE`. Applied **retroactively at display time** in `get_dashboard_data()` when `ov_merchant is None`.
  4. `e_ticket_transactions` (`id`, `account_id`, `tx_datetime`, `tx_type`, `merchant_name`, `location`, `amount`, `balance_after`, `category`, `is_internal_transfer`, `raw_description`, `dedup_hash`, `sync_log_id`, extra JSON metadata).
  5. `transaction_overrides` (`tx_id PRIMARY KEY`, `merchant_name`, `summary`, `tx_type`, `category`, `meta_json TEXT NOT NULL DEFAULT '{}'`, `updated_at`).
     - `ALLOWED_META_FIELDS = ("bus_route", "boarding_stop", "alighting_stop", "youbike_return_alias", "branch_name", "operator_override", "user_note")`.
  6. `transaction_edit_history` (`tx_id`, `field_name`, `old_value`, `new_value`, `edited_at`).
  7. `trip_links` (`id`, `entry_tx_id`, `exit_tx_id`, `link_type`) + `trip_link_history` (undo support).
  8. `bank_transactions` (content-only `dedup_hash` with `UNIQUE(account_id, dedup_hash)`; includes `withdrawal`, `deposit`, `fee`, `balance_after`, `summary`, `counterparty_bank_code`, `counterparty_bank_name`, `counterparty_account`, `counterparty_name`, `branch_code`, `check_no`, `tx_seq`, `machine_peer_bank`, `machine_bank_code`, `machine_id`, `remark`, `memo`, `user_note TEXT NOT NULL DEFAULT ''`, v4 `actual_merchant`/`actual_branch`, `raw_json`, `is_internal_transfer`, `sync_log_id`).
     - `BANK_TX_EDITABLE_FIELDS`: includes `category`, `is_internal_transfer`, `summary`, `counterparty_bank_code`, `counterparty_bank_name`, `counterparty_account`, `counterparty_name`, `branch_code`, `check_no`, `machine_bank_code`, `machine_id`, `fee`, `tx_seq`, `actual_merchant`, `actual_branch`, `remark`, `memo`, `user_note`.
  9. `bank_counterparty_aliases` (`id`, `bank_code`, `account_pattern`, `alias`, `note`, `is_own_account`, `source_account_id`, `default_category`, `updated_at`). Global across banks; `bank_code=""` matches all banks; `account_pattern` supports `*` glob via `fnmatch`.
     - Resolution order for each bank row: `get_bank_data(db_path, extra_own_aliases)` merges synced bank `accounts` (`masked_no` fallback) plus unlocked full account numbers from Vault; matches set `counterparty_is_own_account = True` and default unclassified transactions to `"帳戶互轉"` (`is_internal_transfer = 1`). Otherwise match `(counterparty_bank_code, counterparty_account)` if `counterparty_account` is non-empty; else fallback to `(institution_code or "700", branch_code)` if `branch_code` is non-empty.
  10. `securities_positions`, `securities_settlements` (`T+0`/`T+1`/`T+2`), `securities_profit_loss`, `securities_trades`.

## 3. Parsing & Normalization Rules

### 3.1 Common (`core/normalizer.py`)
- `normalize_text(v)`: Unicode NFKC (full-width ASCII -> half-width) + collapse whitespace + strip.
- `parse_roc_or_iso_date(v)`: ROC year `< 1911` adds `1911`; outputs ISO `YYYY-MM-DDTHH:MM:SS` or `YYYY-MM-DD`.
- `parse_amount(v)`: strips `NT$`, `TWD`, `$`, `元`, `,`, spaces; `(x)` treated as negative; returns `Decimal`.
- `dedup_hash`: ALWAYS computed from immutable raw sync fields (`account_key`, `tx_datetime`, `amount`, `raw_description`, `balance_after`, `occurrence_index`) so changing aliases/overrides never creates duplicate rows on resync.
- Internal transfer evidence (`has_internal_transfer_evidence`): never classify purely by keyword; requires matched own account (exact digits or `*`-masked with >=4 trailing digits), investment settlement match, or bill/top-up match.

### 3.2 Post Office (`700`) v3 (`crawlers/bank_700_post_office.py`)
- **Selenium navigation & waits**:
  - Announcement dismissal: call `_dismiss_announcement_popup(max_rounds=3)` after page load, before filling credentials, and before captcha screenshot (handles native JS `alert`/`confirm`, modal/box buttons matching `確定`/`確認`/`我知道了`/`關閉`, and `#boxclose`/`#boxclose2`/`.boxclose`).
  - After login click: wait up to 20s for `_is_logged_in()`, then wait for `img[src*='loading_t.gif']` to disappear (up to 15s) + 1.0s buffer.
  - Menu expansion: try clicking `交易明細查詢`; if hidden, click parent `帳戶查詢` (`//a[contains(@ng-click, 'siteMapLevelCtrl') and contains(normalize-space(.), '帳戶查詢')]` with fallbacks including JS click `arguments[0].click()`), then click `交易明細查詢`.
  - After query submit & after selecting "全部" pagination: `_wait_loading_done(timeout=25.0)` for `loading_t.gif`, then poll `#resultPage` up to 20s for rows or empty-result text (`查無`/`無符合`/`無交易`).
  - Row selector: primary `#css_table2 .css_tr[ng-repeat*='resultList']`; preserve `<br>` line breaks via `.text` / `innerText` fallback.
  - Guaranteed logout: wrap `_navigate_to_tx_query()` and `_list_passbook_accounts()` inside `try ... finally: self._logout_quietly()`; logout targets `loginOut` and `wsLogout` selectors and accepts confirmation alerts/modals.
- **v3 field rules**:
  1. Strip Excel borders, footer totals, and spaces (half/full-width) in summary; convert ROC datetime to `YYYY-MM-DD HH:MM:SS`.
  2. NFKC normalize full-width ASCII in remark/memo (`ＭＳ３６５` -> `MS365`, `ＤＥＰＳＴ` -> `DEPST`).
  3. Preserve bank-exported `*` masks without adding extra masking.
  4. Merge `續上一筆`/`續上一行` into previous main row without prefix text; associate same-second `手續費` row (`0` fee omitted from main summary).
  5. E-payments (`愛金卡`, `一卡通`, `悠遊付`, `全盈支付`): move fee-column note (`電支儲值`, `電支消費`, `電支轉入`, `DEPST`) into main `remark`; numeric code -> `tx_seq` (NOT `counterparty_account`).
  6. Postal payment (`郵務支付`): first 6 digits -> `branch_code` only (`counterparty_account=""`), rest -> `remark`, no `700`/`中華郵政`.
  7. Interest / card withdrawal (`OF-XXXXXX`): full token -> `counterparty_account`, 6 digits -> `branch_code`, no `700`/`中華郵政`.
  8. Cardless deposit (`無摺存款`): merge remark + continuation lines into `remark`.
  9. Mixed account + name (`0101*****72115 李＊霆`): split into `counterparty_account` + `counterparty_name`.
  10. Internal postal transfer (`網路轉帳`/`行動轉帳` without interbank code): default peer bank `700 中華郵政`.
  11. Machine code regexes (store in `machine_peer_bank`, `machine_bank_code`, `machine_id`, NOT `tx_seq`):
      - `^([A-Za-z0-9]{3})([A-Za-z0-9]{3})-([A-Za-z0-9]+)$`
      - `^([A-Za-z0-9]{2,4})-([A-Za-z0-9]{2,4})-([A-Za-z0-9]+)$`
  12. `is_internal_transfer` remains `False`/`0` (not auto-implemented yet).
  13. UI fallback when `counterparty_account` is empty: show `check_no`, `branch_code`, or `tx_seq`; display resolved `branch_code` alias from `bank_counterparty_aliases` as `.cell-sub` when present.
  14. Purely numeric `counterparty_account` (`< 16` digits) is left-padded via `.zfill(16)` on output **after** computing `dedup_hash`, preventing duplicate rows on resync.

### 3.2b King's Town Bank (`054`) (`crawlers/bank_054_ktb.py`) **`[Implemented]`**
- **Entry & Selenium flow**: `https://netbank.ktb.com.tw/KTBPIB/WebApi/www/#/home` (Angular + Angular Material `confirm-dialog` + PrimeNG `p-table`/`p-calendar`).
  - Login fields: `input[placeholder="身分證字號/統一編號"]`, `input[placeholder="使用者代碼"]`, `input[placeholder="網路銀行密碼"]`, `input[placeholder="圖形驗證碼"]`, submit `div.loginForm button[type="submit"]`.
  - Captcha: `img.form-code` exposes `data:image/png;base64,...` (decoded directly for `CaptchaDialog`); refresh button text `重新產生`.
  - Post-login stacked popups: loop clicking topmost visible `confirm-dialog button`.
  - Navigation: click `asset-summary p-table span.accountDetail` -> `twd-trans-detail`; empty marker `無相關資料`.
  - Guaranteed logout inside `try ... finally`: `li.account a.icon-user-circle-o` -> `div.ui-confirmdialog` button `確定`.
- **Table parsing (`div.ui-table-wrapper`, 8 cols)**: `交易日 | 票號 | 摘要 | 支出 | 存入 | 餘額 | 附註 | 摘要/留言` (ignore `.ui-column-title` mobile labels).
  1. `票號` non-empty -> `check_no` (shown in account column when `counterparty_account` is empty).
  2. Deposit rows (`存入 > 0`): `支出` holds counterparty/source info — 6–20 digits -> `counterparty_account` (left-padded to 16 digits via `zfill(16)`); Chinese bank name -> resolve `counterparty_bank_code`/`counterparty_bank_name` (overrides self code `054` in `附註`); other text (e.g. `自存******`, `晶片卡存款`) -> `remark`.
  3. `附註`: 6 digits (`BBBMMM`) -> `machine_bank_code` + `branch_code`; 3 digits on self cash deposit -> `branch_code`; otherwise `counterparty_bank_code` if not already resolved from bank name.
  4. `摘要/留言`: `CLW{bank3}-{tail}` (`CLW` = Cardless Withdrawal, NOT bank code) -> `machine_bank_code = bank3`, `machine_id = ""`, `remark = ""`, raw text preserved in `memo`/`raw_json` (do NOT parse tail digits into `machine_id` or `tx_seq`); 6–20 digits -> `counterparty_account` (`zfill(16)`); other text -> `memo`.
  5. UI account display (`formatBankAccountHtml()`): pads purely numeric accounts (`> 4` and `< 16` digits) to 16 digits via `padStart(16, "0")`, renders in monospace (`.acct-mono`), and dims excess leading `0`s beyond each bank's typical account length (`BANK_TYPICAL_ACCOUNT_LENGTHS`, with `048: 14`, `054: 12`, `700: 14`, etc.) in `.acct-pad-zero` on both `/accounts/<id>` and `/transactions`.

### 3.3 iPASS (`crawlers/ipass_crawler.py`)
- Source: `window.rawArr` (all rows in one read, no pagination). Minimum 12 columns (+ optional 13th):
  - `0: seq`, `1: raw_time`, `2: tx_type`, `3: raw_place`, `4: raw_amt_html`, `5: raw_balance`, `6: welfare_used`, `7: welfare_balance`, `8: domain_code`, `9: domain_name`, `10: direction`, `11: abs_amt_str`, `12: payback_detail (JSON list)`.
- Amount sign: positive if `direction == "加值"` or (`direction == ""` and `"+"` in `raw_amt_html`); else negative.
- `raw_description`: `f"{raw_time} | {tx_type} | {raw_place} | {domain_name}"`.
- `occ_key` (5-tuple): `(tx_datetime, tx_type, str(amount), raw_place, "" if balance_after is None else str(balance_after))`.
- Bus stop numbers on iPASS are sequence indices (`（站序）`), NOT unique station IDs — never auto-apply alias mapping to them.

### 3.4 EasyCard (`crawlers/easycard_crawler.py`)
- Source: HTML result table rows, minimum 10 columns:
  - `0: raw_time`, `1: tx_type`, `2: raw_place`, `3: raw_amount`, `4: raw_balance`, `5: welfare_discount`, `6: reward_points`, `7: cumulative_count`, `8: cumulative_amount`, `9: raw_provider`.
- Positive tx types: `_POSITIVE_TX_TYPES = ("加值", "自動加值", "退貨", "退款", "儲值", "調整")`.
- `raw_description`: `f"{raw_time} | {tx_type} | {raw_place} | {raw_provider}"`.
- `occ_key` (6-tuple): `(tx_datetime, tx_type, str(amount), raw_place, raw_provider, "" if balance_after is None else str(balance_after))`.
- `transit_target = raw_provider if "-" in raw_provider else (raw_place or merchant_name)`.
- If transit operator matches `客運|公車|巨業交通` and `route_station` is non-empty, set `extra["bus_route"] = route_station`.
- Labels when unedited: TRA displays `（出站）`; bus displays `（路線）`.

### 3.5 Transit Parsing & Trip Merging (`core/transit.py`)
- `parse_transit_info(place_text, tx_type, domain_name, youbike_aliases)`:
  1. YouBike A: `^微笑單車YouBike_(.+?)\s*(2\.0E?)-(.+)$` -> `(region, vehicle_type, station_code)`.
  2. YouBike B: `^YouBike(2\.0E?)_(.+?)-(.+)$` -> `(vehicle_type, region, station_code)`.
     - Alias lookup order: `{region}:{code}`, upper, `{code}`, upper (sources: `core.code_resolver` + `data/youbike_aliases.json`).
  3. TRA catering exclusion: `^(?:台鐵|臺鐵)餐旅[-\s]*(.+)$` -> `is_transit=False`, `operator="台鐵餐旅"`.
  4. Generic hyphen split: first `-` splits `operator` and `route_station`.
  5. Taipei MRT: `^(?:台北|臺北)捷運\s*(.+?)(?:站)?$` -> `operator="台北捷運"`.
  6. TRA (negative lookahead): `^(?:台灣鐵路|臺灣鐵路|台鐵|臺鐵)(?!餐旅|便當|商品|販賣|夢工場|餐廳)\s*(.+?)(?:車站)?$` -> `operator="台鐵"`.
- `merge_consecutive_trips(transactions, manual_links, unlinked_pairs)`:
  - Step 0: apply `manual_links` first; auto-swap if `dt_a > dt_b`.
  - Step 1: skip pairs present in `unlinked_pairs` (bidirectional).
  - Step 2: per `account_id`, sort by `(tx_datetime, id)` asc; merge within `0 <= dt <= 43200s` (12h) for:
    1. `進站/上車` -> `出站/下車` (same operator)
    2. `進站/上車` -> `扣款` (same operator)
    3. consecutive `0` amount `段次扣款` (same operator)
    4. consecutive `0` amount TRA `扣款` (both match TRA hints)
  - Output merged row: `exit_tx` base, summed `amount`, exit `tx_datetime`/`balance_after`, combined `raw_snapshots` & `edit_history`, `trip_info` object with `duration_text`, `is_manual_link`, `merged_raw_ids`.

## 4. UI Contract (Scheme G & Bank Integration)

- **Main transactions table (`/transactions`)** — 6 columns:
  - `交易時間 | 分類 (centered, rowspan="2", border-bottom aligned) | 交易類別 | 交易對象 | 備註／附言 | 交易金額`
  - `交易對象`: primary line (`partyMain`) + deduplicated `.cell-sub` lines (`pushPartySub()` removes duplicates and strips list tags like `(路線)`, `路線:`, `(站序)`, `(出站)`, resolved YouBike short codes via `stripTransitListTags()`).
  - `備註／附言`: primary line for original memo (`origMemo`) + `.cell-sub` for `tx.user_note`; `—` is only rendered when both `origMemo` and `tx.user_note` are empty.
  - Row 2: empty col under `交易時間`; `<td colspan="3">` starting under `交易類別` with inverted institution badge + account label + action buttons; balance right-aligned in col 6.
  - Vertical align: `middle` on Row 1 and spanned category cell; horizontal align: `center` on category `th` & `td.tx-e-cat`.
  - Unified hover: `mouseenter`/`mouseleave` toggles `.is-pair-hover` on both rows sharing `data-tx-pair="${tx.id}"`.
  - Institution badge colors (`10.5px`, white text, `border-radius: 5px`): `post #1B7F4B`, `ktb #D93B08`, `skbank #C8102E`, `ipass #0E78A8`, `easycard #2554B0`, `icash #B86B14`, `sec #0F7D72`, default `#475569`.
  - Institution display names: full official name on account pages (`core/institutions.py` `_RAW_BANKS` / DB `institutions.name`); short name on `/transactions` (`INST_SHORT_NAMES` + `getShortInstitutionName()` with full-name `title` tooltip).
  - Plain text & half-width rules: transaction type renders as plain text (no `.badge.neutral` pill background); `已編輯` badge removed; YouBike `（還車站）` / `還車站` suffix removed; `toHalfWidth()` applied inside `esc()` so all rendered strings use half-width characters.
  - Merged trip display format: same station `台北站(12:01→12:09) · 7 分鐘`; different stations `台北站(19:28) → 桃園站(20:35) · 1 小時 7 分`.
  - Internal transfer row graying is currently **`[Deferred]`** (`.internal-transfer-row` stays full opacity).
  - Scheme F single-row layout is showcase-only (`output/_build_4layouts.py`, gitignored); Scheme G is **`[Implemented]`** on `/transactions`.
- **Three-layer merchant vs note**:
  - Merchant (`effective_merchant` / `transit_operator`) -> primary cell.
  - Structured detail (`branch_name`, `bus_route`, `trip_info`, `resolved_counterparty_name`) -> `.cell-sub`.
  - Personal note (`user_note` in `transaction_overrides.meta_json` for e-tickets; `bank_transactions.user_note` for banks) -> `.cell-note` (`備註:...`), editable from both detail modal and edit modal.
- **Bank rows, modals & write APIs**:
  - `normalizeBankTxForDashboard(tx)` maps `BANK_DATA.transactions` using negative IDs (`id: -Number(tx.id)`, `bank_id: Number(tx.id)`), preserves `counterparty_bank_code`, `counterparty_account`, `check_no`, `branch_code`, `tx_seq`, `user_note`, and sorts desc by `tx_datetime`.
  - Account column on `/transactions` and `/accounts/<id>` uses `.acct-mono` + `formatBankAccountHtml()` (left-padded to 16 digits via `padStart(16, "0")` with excess leading zeros dimmed in `.acct-pad-zero`).
  - Standalone `原始` button removed; 4-column raw sync table (`唯一代碼 / 序號 | 同步時間 | 原始時間 | 原始摘要`) is embedded inside `#detailModal` and `#bankTxDetailModal`.
  - `#bankTxDetailModal` is placed at top level (read-only except `#bankTxUserNoteInput` + save button); `#bankTxEditModal` edits all 15 `BANK_TX_EDITABLE_FIELDS` with per-field `復原` buttons.
  - Write APIs (CSRF-protected via `CSRF_TOKEN`): `POST /api/accounts/rename`, `POST /api/bank/tx/note`, `POST /api/bank/tx/edit`, own-account save/delete (sends `X-CSRF-Token: CSRF_TOKEN`).

## 5. Verification Commands, Acceptance Notes & Git Rules

```powershell
.\main.py                                           # interactive menu: 1 prod sync, 2 test sync, 3 prod web (8766), 4 test web (8767)
.\main.py --sync / --sync-test / --web / --web-test # CLI shortcuts (--test aliases --sync-test)
python -m web.dashboard_server                      # prod: 127.0.0.1:8766 (auto-migrates DB via init_db())
python -m web.dashboard_server --test               # test: 127.0.0.1:8767
python -m crawlers.bank_700_post_office             # MUST use -m so repo root is on sys.path
python -m crawlers.bank_054_ktb                     # KTB 054 crawler module
python -m crawlers.bank_103_skbank                  # Shin Kong 103 crawler module
python -m tools.test_env check
python -m tools.delete_sync --self-test --test
```

- **Regression tests (`[Implemented]`)**: pytest suite under `tests/` (covering config single source, `code_aliases`, DB indexes/FKs, Post Office v3, Shin Kong `103` parser & 4-digit agent code rule, e-tickets, normalizer, transit, vault, and security checks). Run via `.\.venv\Scripts\python.exe -m pytest -v`.
- **Planned CNN captcha spec (`[Planned]`)**: document training dataset, accuracy threshold, auto-fill hook, and fallback-to-`CaptchaDialog` rules in a separate spec once implemented (current code uses `CaptchaDialog` manual input).
- Commit on feature branches (`TEMU2015 <my-email@gmail.com>`); push only when explicitly requested for PR preparation.
- Never commit `data/`, `output/`, `.env`, `captcha.png`, `shioaji.log`, or `.env.example`.
- Never hardcode or log real personal IDs, passwords, full account numbers, or raw personal memos in source code or documentation.
