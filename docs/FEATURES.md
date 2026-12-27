# BankDataCollector 功能總覽與明細拆解規格

> 最後更新：2026-12-27（UTC+8）

本文件整理專案目前已實作的功能、資料表結構、電子票證／銀行／證券明細拆解規則、測試模式與網頁介面規格，作為人類閱讀與後續維護的單一參考來源。

> 若需要供其他 LLM 直接重建等價架構的機器友善技術規格，請參閱同目錄的 [LLM_REBUILD_SPEC.md](LLM_REBUILD_SPEC.md) 與 [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md)。

## 一、已實作功能總覽

- **電子票證同步與交通解析**
  - 支援悠遊卡（EasyCard）、一卡通（iPASS）、愛金卡（icash 2.0）歷史交易同步，透過 `dedup_hash` 去重寫入 `e_ticket_transactions`。
  - 內建台鐵、台北捷運、YouBike 與公車／客運解析（`core/transit.py`），可拆分業者、路線與站點，並支援連續進出站合併（`trip_links`）、手動連結／解除連結與復原（`trip_link_history`）。
  - 驗證碼：`[已實作]` 本機視窗人工輸入（`crawlers/captcha_dialog.py`，彈出時自動置頂並取得 Windows 前景鍵盤焦點）；`[規劃中]` CNN 驗證碼辨識與自動填入（如 `icash` 爬蟲）。
- **銀行明細同步與解析**
  - **中華郵政（`700`）**：`crawlers/bank_700_post_office.py` 已實作中華郵政 v3 定案解析規則（詳見第二節）。登入頁與截圖驗證碼前自動呼叫 `_dismiss_announcement_popup()` 關閉公告彈窗；登入後自動等待 `loading_t.gif` 消失，再展開側邊選單 `帳戶查詢` → `交易明細查詢`（含 JS 點擊備援），保留 `<br>` 換行；純數字與含 `*` 遮罩 `counterparty_account`（`< 16` 碼）於計算 `dedup_hash` 後自動左補零至 16 碼。
  - **京城銀行（`054`）**：`crawlers/bank_054_ktb.py` 支援 Angular Material + PrimeNG `div.ui-table-wrapper`（8 欄）唯讀爬取與離線 HTML 解析，整合 `EncryptedVault`（`inst="054"`，欄位 `id_no`、`user_id`、`password`）與 `CaptchaDialog`（直接解碼 `img.form-code` base64 PNG）；支援 `票號`（`check_no`）欄位、存入列 `支出` 欄反向來源解析、`CLW` 無卡提款保留原文不拆解序號。
  - **臺灣新光商業銀行（`103`）**：`crawlers/bank_103_skbank.py` 已整合至 `main.py` 並附單元測試 `tests/test_skbank_parser.py`，品牌標籤配色 `#C8102E`；支援備註規則（含 `備註1 == 對方帳號` 時省略重複顯示）；`_parse_agent_bank()` 遇純 4 碼代理行時僅寫入 `branch_code`，禁止自動將銀行別設為 `103` 或 `臺灣新光商業銀行`。
  - 三家銀行爬蟲（`054`、`103`、`700`）皆於 `try ... finally` 內執行安全登出，支援 `--test` 旗標寫入隔離測試資料庫，並於主流程及獨立 CLI 執行時透過 `save_synced_bank_account_no()` 將完整帳號加密寫入 `data/vault.db`（標籤格式 `{base}::{CUR}::{tail}_{short_hash}`）。
- **證券純帳務唯讀同步（永豐金證券 `9A00`）**
  - `crawlers/sec_9a00_sinopac.py` 同步庫存市值（`securities_positions`）、交割款 T+0／T+1／T+2（`securities_settlements`）、已實現損益（`securities_profit_loss`）與當日成交（`securities_trades`）。
- **整合入口（`main.py`）與網頁儀表板（`web/dashboard_server.py`）**
  - `main.py` 提供互動式主選單與 CLI 旗標：`1` / `--sync` 執行正式帳戶同步（`data/bank_collector.db`）；`2` / `--sync-test`（或 `--test`）執行測試帳戶同步（`data/bank_collector_test.db`）；`3` / `--web` 啟動正式儀表板（`127.0.0.1:8766`）；`4` / `--web-test` 啟動測試儀表板（`127.0.0.1:8767`，顯示頂部琥珀色 `測試模式（TEST MODE）` 警示橫幅）。同步多個目標時共用**單一 Chrome 瀏覽器**，開啟新分頁後立即關閉前一分頁，完成後於 `finally` 立即關閉。
  - 帳戶頁（`/accounts`）依銀行／證券／電子票證大類再細分機構群組（`.account-inst-group`）；未解鎖時銀行帳號顯示**末五碼**（`****{digits[-5:]}`），郵局含 `*` 遮罩帳號支援 16 碼補零，`GR-` 劃撥帳號不加 `700` 前綴；**解鎖 Vault 後儀表板全面顯示解密後的完整明碼帳號**。
  - 提供 `/overview`、`/accounts`、`/accounts/<id>`、`/transactions`、`/raw`、`/rules`、`/naming`、`/vault` 八個頁面（已移除獨立 `/own-accounts` 頁面，保留 `GET /api/own-accounts`）；支援帳戶更名（`POST /api/accounts/rename`）、銀行交易個人備註儲存（`POST /api/bank/tx/note`）與銀行交易全欄位編輯／逐欄復原（`POST /api/bank/tx/edit`，含 `is_internal_transfer` 支出／收入／帳戶互轉切換、分類群組下拉選單與 `.bank-combo` 搜尋式銀行代碼／名稱下拉選單）。
  - 銀行明細檢視視窗內嵌命名表單（`#bankInlineAliasBox`），可停留原頁面直接命名對方帳號或局號；點擊編輯別名時導向 `/naming`。
  - **電子支付條件式欄位（Schema v4）**：`bank_transactions` 新增 `actual_merchant`、`actual_branch`，前端透過 `isEPaymentBankTx()` 比對 `config/e_payments.json`（`387` 連加電子支付／LINE Pay Money、`388`–`397` 各專營業者、以及 `808` 玉山兼營僅比對關鍵字），僅命中電子支付業者時於編輯視窗顯示「實際店家／實際據點」欄位。
- **全局規則管理（`/rules`）與代碼／名稱管理（`/naming`）**
  - 原 `/rules` 拆分為 **`/rules`（規則）** 與 **`/naming`（代碼與名稱管理）** 兩個頂層頁面。
  - `/naming` 管理分行（局號）命名、銀行帳號命名、**本人帳號**（`#namingTabOwn`）、YouBike 站點命名、商家／分店代碼命名；所有刪除操作（`deleteCodeMapItem`、`deleteBankCounterpartyAlias`、`deleteCustomRule`）皆附 `confirm()` 確認視窗。
  - **本人帳號與自動互轉辨識（Schema v5/v6）**：`/naming` → `本人帳號` 自動匯入已同步銀行帳戶（解鎖時顯示完整帳號，未解鎖時回退遮罩碼），依 `(bank_code, account_no/pattern)` 升冪排序，支援手動修改名稱（`POST /api/accounts/rename`）與手動新增（帶 `X-CSRF-Token`）；`get_bank_data()` 自動併入已同步銀行 `accounts` 與解鎖後 Vault 完整帳號比對對方戶名，命中本人帳戶時標記 `counterparty_is_own_account = True` 並將未分類交易預設為「帳戶互轉」（`is_internal_transfer = 1`）。
  - **SQLite 統一儲存與即時套用**：`code_aliases` 資料表統一管理 `YOUBIKE`、`MCDONALDS`、`BUS`、`CONVENIENCE`；查詢顯示時即時套用 `resolve_merchant_code()`，修改後舊明細立刻更新（免重爬）。API：`POST /api/codemap/save`、`POST /api/codemap/delete`。
  - **分類群組與規則**：`categories` 資料表含 `group_name`（`expense`／`income`／`transfer`）；`core/categories.py` 的 `MERCHANT_RULES` 單一來源自 `config/categories.json`；`builtin_rule_states` 與 `custom_category_rules` 支援變更前影響預覽與回溯套用。
  - **唯讀基準設定（`config/`）**：保留共用的 `banks.json`（37 家銀行代碼／全稱／簡稱／常見帳號長度）、`categories.json`（預設分類與規則種子）與 `e_payments.json`（電子支付業者清單與別稱關鍵字）。已移除地區性的 `config/code_map.json`、`data/code_map.json`、`vault_web.py`、`crawlers/ic_card_crawler.py` 與 `chromedriver-win64/`（改由 Selenium Manager 自動管理）。
- **憑證加密保險箱（`/vault`）與登入保護**
  - 本機 AES-256-GCM 加密儲存於 `data/vault.db`，開啟網頁預設顯示登入解鎖畫面（`#vaultLoginGate` + `body.login-locked`），須透過 `POST /api/unlock` 解鎖後方可檢視儀表板與完整明碼帳號。
  - 含 `Host` 標頭檢查、解鎖失敗冷卻與閒置自動鎖定；憑證 UI 隱藏內部同步用 `account_no` 項目（`::` 標籤），且 `_sync_vault_labels_to_db()` 與 `_enrich_dashboard_with_vault()` 略過內部 `::` 標籤以免覆蓋使用者 `accounts.alias`。
  - `_match_vault_entry()` 優先比對 `institution_code` 避免跨銀行末碼衝突。
- **全局測試模式與批次同步回滾工具**
  - `tools/test_env.py`：管理測試資料庫初始化、快照備份與環境檢查。
  - `tools/seed_fixtures.py`：產生隔離的 seed 測試資料。
  - `tools/delete_sync.py`：依 `sync_log_id` 安全刪除特定批次的同步紀錄與連動子表。

## 二、明細拆解與解析規格

### 1. 中華郵政（`700`）v3 定案解析與顯示規則

對應模組：`crawlers/bank_700_post_office.py`、`core/db.py`、`web/static/dashboard.js`。

1. **外框與時間正規化**：去除 Excel 外框列並略過頁尾統計列；民國日期與時間轉換為標準 `YYYY-MM-DD HH:MM:SS`；移除摘要欄位中的半形與全形空白。
2. **全形字元正規化**：主備註／附言中的全形 ASCII 字元轉為半形（例如 `ＭＳ３６５` → `MS365`、`ＤＥＰＳＴ` → `DEPST`）。
3. **帳號遮罩原則**：不對對方帳號額外進行遮罩，僅保留銀行原始匯出資料中已有的 `*`。
4. **續行與手續費列合併**：`續上一筆`／`續上一行` 去除空白後直接併入前筆主明細，不保留前綴文字；同秒出現的 `手續費` 列關聯至主交易，若手續費為 `0` 元則不於主摘要顯示。
5. **電子支付交易歸位（`愛金卡`、`一卡通`、`悠遊付`、`全盈支付`）**：原位於手續費欄的附言（如 `電支儲值`、`電支消費`、`電支轉入`、`DEPST`）移至主 `remark`（`DEPST` 原樣保留）；附帶純數字代碼寫入 `tx_seq`，**不寫入** `counterparty_account`。
6. **郵務支付**：前 6 碼僅寫入 `branch_code`（`counterparty_account` 保持空白），後方文字寫入 `remark`，不填入 `700`／`中華郵政`。
7. **利息與卡片提款（`OF-XXXXXX`）**：`OF-XXXXXX` 寫入 `counterparty_account`，並擷取 6 碼寫入 `branch_code`，不填入 `700`／`中華郵政`。
8. **無摺存款**：主備註與續行內容合併寫入 `remark`。
9. **混合帳號與戶名備註**：如 `0001*****99999       王＊明`，自動拆分為 `counterparty_account` 與 `counterparty_name`。
10. **自行轉帳預設銀行**：`網路轉帳`／`行動轉帳` 且無跨行代碼時，對方銀行預設補為 `700 中華郵政`。
11. **機器碼雙格式解析**：
    - `^([A-Za-z0-9]{3})([A-Za-z0-9]{3})-([A-Za-z0-9]+)$`
    - `^([A-Za-z0-9]{2,4})-([A-Za-z0-9]{2,4})-([A-Za-z0-9]+)$`
    - 拆分寫入 `machine_peer_bank`、`machine_bank_code`、`machine_id`（**不寫入** `tx_seq`）。
12. **內部轉帳旗標**：`is_internal_transfer` 暫不自動實作（維持 `False`／`0`）。
13. **帳號欄回退、16 碼補零與局號別名**：純數字 `counterparty_account`（`< 16` 碼）於計算 `dedup_hash` 後自動左補零至 16 碼（不影響重同步去重）；`counterparty_account` 為空時，帳號欄直接回退顯示 `branch_code` 或 `tx_seq`；若 `bank_counterparty_aliases` 中有對應 `700` + `branch_code` 的規則，下方會以 `.cell-sub` 灰色副標顯示局名。

### 1b. 京城銀行（`054`）解析規則

對應模組：`crawlers/bank_054_ktb.py`、`core/db.py`、`web/static/dashboard.js`。

1. **登入與驗證碼**：Angular + Angular Material `confirm-dialog` + PrimeNG `p-table`／`p-calendar`；驗證碼 `img.form-code` 為 inline `data:image/png;base64,...`，直接解碼交由 `CaptchaDialog` 處理；登入後自動逐層關閉提示彈窗，並於 `try ... finally` 執行安全登出。
2. **8 欄表格解析（`div.ui-table-wrapper`）**：欄位為 `交易日 | 票號 | 摘要 | 支出 | 存入 | 餘額 | 附註 | 摘要/留言`（忽略 `.ui-column-title` 行動版標籤）。
3. **票號欄位（`check_no`）**：非空值寫入 `bank_transactions.check_no`；若 `counterparty_account` 為空，帳號欄改顯示票號。
4. **存入列反向來源解析**：`存入 > 0` 時，`支出` 欄存放對方／來源資訊——純數字（6–20 碼）寫入 `counterparty_account` 並補零至 16 碼；中文銀行名稱解析為對方銀行代碼與名稱（覆蓋 `附註` 中的自行代碼 `054`）；其餘文字（如 `自存******`、`晶片卡存款`）寫入 `remark`。
5. **無卡提款（`CLW{bank3}-{tail}`）**：`CLW` 為無卡提款代碼（非銀行代碼），僅將 `bank3` 寫入 `machine_bank_code`，`machine_id` 與 `remark` 保持空白，原始字串保留於 `memo`／`raw_json`，不拆解尾碼為機號或序號。
6. **等寬帳號與前導零淡化**：前端 `formatBankAccountHtml()` 於 `/accounts/<id>` 與 `/transactions` 皆將純數字帳號（`> 4` 碼且 `< 16` 碼）左補零至 16 碼、採用 `.acct-mono` 等寬字體，並依各銀行常見帳號長度（`048` 王道銀行 14 碼、`054` 京城 12 碼、`700` 郵局 14 碼等）將多餘前導 `0` 以 `.acct-pad-zero` 淺灰顯示。

### 2. 一卡通（iPASS）解析規則

對應模組：`crawlers/ipass_crawler.py`。

- **資料來源**：直接讀取結果頁的 `window.rawArr`（免翻頁），每列至少需 12 欄（第 13 欄選填）：

| 索引 | 欄位意義 | 處理方式 |
| --- | --- | --- |
| `row[0]` | 序號 `seq` | `normalize_text()`，存入 `extra.seq` |
| `row[1]` | 原始時間 `raw_time` | 經 `parse_roc_or_iso_date()` 轉 ISO 8601 |
| `row[2]` | 交易類別 `tx_type` | 空白時依正負補 `"加值"` 或 `"扣款"` |
| `row[3]` | 場所／站點 `raw_place` | 存入 `location` 並交由 `resolve_merchant_code()` 與 `parse_transit_info()` 解析 |
| `row[4]` | 原始金額 HTML `raw_amt_html` | 當 `row[11]` 非純數字時作為金額萃取備援 |
| `row[5]` | 交易後餘額 `raw_balance` | 轉為 `Decimal`；首筆非空值設為 `latest_balance` |
| `row[6]` | 社福點數使用 `welfare_used` | 存入 `extra.welfare_used` |
| `row[7]` | 社福點數餘額 `welfare_balance` | 存入 `extra.welfare_balance` |
| `row[8]` | 領域代碼 `domain_code` | 存入 `extra.domain_code` |
| `row[9]` | 領域名稱 `domain_name` | 傳入 `parse_transit_info()` 輔助判斷是否為交通交易 |
| `row[10]` | 方向 `direction` | `"加值"` 或（空白且 `row[4]` 含 `"+"`）為正數，其餘為負數 |
| `row[11]` | 金額絕對值 `abs_amt_str` | 符合 `^\d+(?:\.\d+)?$` 直接轉 `Decimal` |
| `row[12]` | 回饋明細 JSON `payback_detail` | 若存在且為合法 JSON list 存入 `extra.payback_detail` |

- **原始摘要格式**：`f"{raw_time} | {tx_type} | {raw_place} | {domain_name}"`（`dedup_hash` 固定以此計算，避免後續調整別名或規則時產生重複紀錄）。
- **同秒去重索引 `occ_key`（5-tuple）**：`(tx_datetime, tx_type, str(amount), raw_place, "" if balance_after is None else str(balance_after))`。
- **公車顯示標註**：當 `operator` 含 `客運|公車|巨業交通` 且尚無上下車站點覆寫時，前端顯示為 `（站序）`（iPASS 公車原始欄位記錄的是站序而非唯一代碼，因此不自動套用站序別名對照）。

### 3. 悠遊卡（EasyCard）解析規則

對應模組：`crawlers/easycard_crawler.py`。

- **資料來源**：結果頁表格每列至少 10 欄：

| 索引 | 欄位意義 | 處理方式 |
| --- | --- | --- |
| `row[0]` | 原始時間 `raw_time` | 經 `parse_roc_or_iso_date()` 轉 ISO 8601（空值跳過） |
| `row[1]` | 交易類別 `tx_type` | 正向判定集合 `_POSITIVE_TX_TYPES = ("加值", "自動加值", "退貨", "退款", "儲值", "調整")` |
| `row[2]` | 場所／站點 `raw_place` | 作為商家與交通解析主來源 |
| `row[3]` | 金額 `raw_amount` | 取絕對值後依 `tx_type` 決定正負號 |
| `row[4]` | 交易後餘額 `raw_balance` | 轉為 `Decimal`；首筆非空值設為 `latest_balance` |
| `row[5]` | 社福優惠 `welfare_discount` | 存入 `extra.welfare_discount` |
| `row[6]` | 回饋點數 `reward_points` | 存入 `extra.reward_points` |
| `row[7]` | 累計次數 `cumulative_count` | 存入 `extra.cumulative_count` |
| `row[8]` | 累計金額 `cumulative_amount` | 存入 `extra.cumulative_amount` |
| `row[9]` | 業者／系統 `raw_provider` | 含 `"-"` 時優先作為交通解析目標（`transit_target`） |

- **原始摘要格式**：`f"{raw_time} | {tx_type} | {raw_place} | {raw_provider}"`。
- **同秒去重索引 `occ_key`（6-tuple）**：`(tx_datetime, tx_type, str(amount), raw_place, raw_provider, "" if balance_after is None else str(balance_after))`。
- **公車路線自動填入**：若 `transit_info.is_transit` 為真、`operator` 符合 `客運|公車|巨業交通` 且 `route_station` 非空，自動寫入 `extra["bus_route"]`。
- **台鐵／公車顯示標註**：悠遊卡台鐵尚無進出站覆寫時標註 `（出站）`；公車尚無上下站覆寫時標註 `（路線）`。

### 4. 共用交通拆解與連續行程合併（`core/transit.py`）

- **不改動原始同步列**：所有拆解與合併皆僅於查詢／顯示階段執行。
- **`parse_transit_info(place_text, tx_type, domain_name, youbike_aliases)` 順序**：
  1. **YouBike 格式 A**：`^微笑單車YouBike_(.+?)\s*(2\.0E?)-(.+)$`（依序擷取 `region`, `vehicle_type`, `station_code`）。
  2. **YouBike 格式 B**：`^YouBike(2\.0E?)_(.+?)-(.+)$`（依序擷取 `vehicle_type`, `region`, `station_code`）。
     - 別名查詢順序：`{region}:{station_code}` → 大寫 → `{station_code}` → 大寫（來源合併 `core.code_resolver` 與 `data/youbike_aliases.json`）。
     - `operator = f"YouBike ({region})"`，有別名時 `route_station = f"{vehicle_type} · {alias} ({station_code})"`。
  3. **台鐵餐旅排除**：`^(?:台鐵|臺鐵)餐旅[-\s]*(.+)$` 標記 `is_transit=False`，`operator="台鐵餐旅"`，歸類飲食。
  4. **一般含 `-` 拆分**：以第一個 `-` 切分為 `operator` 與 `route_station`（同時涵蓋一般商店如 `萊爾富便利商店-004440` 與交通如 `台灣鐵路-台南站`）。
  5. **台北捷運**：`^(?:台北|臺北)捷運\s*(.+?)(?:站)?$` → `operator="台北捷運"`。
  6. **台鐵（含負向先行排除）**：`^(?:台灣鐵路|臺灣鐵路|台鐵|臺鐵)(?!餐旅|便當|商品|販賣|夢工場|餐廳)\s*(.+?)(?:車站)?$` → `operator="台鐵"`。
  7. **交通判斷提示詞**：
     - `_TRANSIT_NAME_HINTS`：`台灣鐵路`、`臺灣鐵路`、`台鐵`、`臺鐵`、`高鐵`、`捷運`、`客運`、`公車`、`巨業交通`、`YouBike`、`微笑單車`、`輕軌`、`渡輪`
     - `_TRANSIT_DOMAIN_HINTS`：`臺鐵`、`台鐵`、`高鐵`、`捷運`、`公車`、`客運`、`輕軌`、`渡輪`、`單車`
     - `tx_type` 提示：`進站`、`出站`、`上車`、`下車`、`段次`、`里程`
- **`merge_consecutive_trips(transactions, manual_links, unlinked_pairs)` 規則**：
  1. **手動連結最優先（`manual_links`）**：若使用者選反順序，自動以較早時間作為 `entry_tx`、較晚作為 `exit_tx`。
  2. **手動解除封鎖（`unlinked_pairs`）**：雙向檢查 `(a, b)` 與 `(b, a)`，曾被使用者解除者不再自動配對。
  3. **自動配對視窗**：限**同一 `account_id`**、時間差 `0 <= duration_sec <= 43200`（12 小時內），按 `(tx_datetime, id)` 升冪掃描，符合以下任一組合即合併：
     - `進站`／`上車` → `出站`／`下車`（同業者 `_same_operator`）
     - `進站`／`上車` → `扣款`（同業者）
     - 連續兩筆 `0` 元 `段次扣款`（同業者）
     - 台鐵連續兩筆 `0` 元 `扣款`（不限制 `operator` 字串完全一致，只需兩筆皆屬台鐵 hints）
  4. **合併結果欄位**：以出站交易為主體，`amount` 為兩筆總和，`tx_datetime` 與 `balance_after` 取自出站，`raw_snapshots` 與 `edit_history` 合併保留兩筆，並附上 `trip_info`（起迄 ID、時間、站點、耗時文字 `duration_text`、`is_manual_link`）。

### 5. 三層資料拆分：交易商家 vs 地點／路線 vs 個人備註

- **交易商家**（`effective_merchant`／`transit_operator`）：標準化店家、營運商或收款帳號主名稱，顯示於主欄位。
- **地點／路線細節**（`branch_name`、`bus_route`、`trip_info`、`resolved_counterparty_name`）：系統拆解或別名對應的結構化資訊，顯示於第二行灰色副標（`.cell-sub`），不被個人備註覆蓋。
- **個人備註**（`user_note`）：自由文字交易用途（例如訪友、贈禮、報帳），存於 `transaction_overrides.meta_json` 的 `user_note` 鍵值（免修改 schema），於編輯視窗獨立輸入並在方案 G 備註欄以 `.cell-note` 獨立一行顯示「備註：...」。

### 6. 證券同步欄位

- `securities_positions`：庫存部位與現價，`accounts.last_balance` 存 `Σ(現價 × 股數)`。
- `securities_settlements`：依 `T+0`／`T+1`／`T+2` 記錄交割日與應收／應付交割金額。
- `securities_profit_loss`：已實現損益紀錄。
- `securities_trades`：當日成交紀錄。

## 三、爬蟲命名規範

規劃原則為依據**機構代碼（數字）及其英文名稱**命名，以便從檔名直接辨識對應機構：

- 銀行／郵局：例如中華郵政（`700`）、第一銀行（`007`）、台新銀行（`812`）
- 證券：例如永豐金證券（`9A00`）、台新證券（`9B00`）
- 電子票證（無金融機構數字代碼）：維持 `ipass`、`easycard`、`icash`

> **Python 模組命名限制提醒**：Python 語法不允許以數字開頭的模組進行標準 `import`（例如 `from crawlers.700_post_office import ...` 會產生 `SyntaxError`，目前 `tools/seed_fixtures.py` 有匯入 `parse_post_office_rows`）。因此建議實際更名時採用合法識別字格式（例如 `bank_700_post_office.py` 或 `post_office_700.py`、`sec_9a00_sinopac.py`），確認命名偏好後再一併調整所有匯入點。

## 四、網頁介面：方案 G 雙列排版與銀行整合

- **主明細表（`/transactions`）採用新版雙列排版**：
  - 表頭 6 欄：`交易時間 | 分類（置中） | 交易類別 | 交易對象 | 備註／附言 | 交易金額`。
  - 「交易對象」大黑字顯示帳號／業者主名稱，小灰字顯示去重後的戶名／分店／路線／站點（透過 `stripTransitListTags()` 移除列表冗餘標籤如 `(路線)`、`路線:`、`(站序)`、`(出站)` 及已解析之 YouBike 短碼，僅於明細視窗顯示；同文字副標自動去重）。
  - 「備註／附言」大黑字顯示原有備註，小灰字顯示可編輯的使用者備註（僅在兩者皆空時顯示 `—`）。
  - 「分類」位於時間右側，`rowspan="2"` 跨滿整筆交易兩列，上下左右置中且底線對齊整筆交易底部。
  - 第二列反白機構標籤＋帳戶名稱從「交易類別」下方開始跨欄（`colspan="3"`），右側顯示「結存」。
  - 滑鼠滑過上下任一列皆透過 `.is-pair-hover` 同步反灰。
  - 機構反白標籤配色（`10.5px`）：郵政 `#1B7F4B`、京城 `#D93B08`、新光 `#C8102E`、一卡通 `#0E78A8`、悠遊卡 `#2554B0`、愛金卡 `#B86B14`、證券 `#0F7D72`、預設 `#475569`。
  - 銀行名稱顯示原則：帳戶頁顯示全稱（來源 `core/institutions.py` `_RAW_BANKS` 與 DB `institutions.name`），`/transactions` 則顯示簡稱（`INST_SHORT_NAMES`／`getShortInstitutionName()`）並以 `title` 提示全稱。
  - 顯示精簡與半型規範：交易類別改為純文字（移除 `.badge.neutral` 灰底膠囊）、移除「已編輯」標籤、YouBike 移除「還車站」後綴、`esc()` 內建 `toHalfWidth()` 統一轉半型字元。
  - 合併旅程精簡格式：同站進出顯示 `台南站(12:01→12:09) · 7 分鐘`；異站顯示 `民雄站(19:28) → 善化站(20:35) · 1 小時 7 分`。
  - 內部互轉反灰效果目前暫停（`.internal-transfer-row` 維持不變淡）。
- **銀行交易整合與編輯功能**：
  - 前端 `normalizeBankTxForDashboard()` 以負數 `id`（`-tx.id`）將 `BANK_DATA.transactions` 合併至主明細，保留 `counterparty_bank_code`、`counterparty_account`、`check_no`、`branch_code`、`tx_seq`、`user_note`。
  - `/transactions` 與 `/accounts/<id>` 兩處的銀行純數字帳號皆透過 `formatBankAccountHtml()` 補足至 16 碼、採用 `.acct-mono` 等寬字元，並以 `.acct-pad-zero` 將多餘前導 `0` 淺灰顯示。
  - 移除獨立「原始」按鈕，將 4 欄原始同步資訊表（`唯一代碼 / 序號 | 同步時間 | 原始時間 | 原始摘要`）併入明細視窗（`#detailModal`、`#bankTxDetailModal`）。
  - `#bankTxDetailModal` 移至頂層（僅個人備註可編輯並儲存）；銀行交易另提供完整編輯視窗 `#bankTxEditModal`（可編輯 15 欄並附逐欄「復原」按鈕），帳戶頁標題旁提供「編輯名稱」按鈕。
  - 銀行交易原始摘要透過 `formatBankRawPipe()` 轉為 `" | "` 分隔文字（不顯示原始 JSON 字串）。

## 五、資料庫結構、測試模式與常用指令

- **資料庫路徑**：正式庫 `data/bank_collector.db`、測試庫 `data/bank_collector_test.db`、備份目錄 `data/backups/`。
- **批次追蹤欄位**：`e_ticket_transactions`、`bank_transactions`、`securities_positions`、`securities_settlements`、`securities_profit_loss`、`securities_trades` 皆含 `sync_log_id INTEGER`，供 `tools/delete_sync.py` 回滾。
- **全局測試模式**：設定 `BDC_TEST_MODE=1` 或傳入 `--test`。

```powershell
# 互動式整合選單（1: 正式同步 / 2: 測試同步 / 3: 正式儀表板 8766 / 4: 測試儀表板 8767）
.\main.py

# CLI 快捷啟動（網頁伺服器呼叫 web.dashboard_server.run_server()）
.\main.py --sync
.\main.py --sync-test   # 或 --test
.\main.py --web
.\main.py --web-test

# 啟動正式／測試模式整合伺服器（啟動時自動執行 init_db() 遷移）
python -m web.dashboard_server
python -m web.dashboard_server --test

# 執行個別銀行唯讀同步（需使用 -m 模組執行；會同步加密寫入完整帳號至 vault.db）
python -m crawlers.bank_700_post_office
python -m crawlers.bank_054_ktb
python -m crawlers.bank_103_skbank

# 測試模式檢查與回滾工具自我測試
python -m tools.test_env check
python -m tools.delete_sync --self-test --test
```

## 六、Git 版本控制分類

| 路徑／檔案 | 是否納入 Git | 說明 |
| --- | --- | --- |
| `core/`、`crawlers/`、`web/`、`tools/`、`tests/` | 納入 | 專案正式程式碼與 pytest 測試 |
| `docs/DATABASE_SCHEMA.md`、`docs/FEATURES.md`、`docs/LLM_REBUILD_SPEC.md`、`README.md`、`TODO.md` | 納入 | 資料庫說明、功能規格、重建規格與專案文件 |
| `data/`（`*.db`、`youbike_aliases.json` 等） | 不納入（`.gitignore`） | 真實交易資料、本機別名與加密憑證 |
| `output/`（如 `four_layouts_showcase.html`、`post_office_showcase.html`） | 不納入（`.gitignore`） | 本機產出的排版展示頁與匯出檔 |
| `.env`、`captcha.png`、`shioaji.log`、`HANDOFF.md` | 不納入（`.gitignore`） | 環境變數、暫存圖、日誌與交接筆記 |

開發流程以 feature 分支進行提交，確認測試與文件更新後再推送遠端建立 PR。
