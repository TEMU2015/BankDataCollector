# BankDataCollector

> 最後更新：2026-12-26 16:05（UTC+8）

本機優先（Local-First）的台灣銀行與電子票證交易資料蒐集、憑證加密管理與消費分析儀表板。所有敏感資料皆以 AES-256-GCM 加密儲存於本機 `data/vault.db`，網頁管理介面僅綁定 `127.0.0.1` 並驗證 `Host` 標頭。

## 功能特色

- **電子票證與交通解析**
  - 支援悠遊卡（EasyCard）、一卡通（iPASS）、愛金卡（icash 2.0）歷史交易同步與去重儲存（`dedup_hash`）。
  - 內建台鐵、台北捷運、YouBike 與公車／客運解析，自動拆分營運業者、路線與進出站點，並支援連續進出站合併與手動連結／解除／復原。
  - 驗證碼採用本機視窗人工輸入（`captcha_dialog`），不進行自動化繞過。
- **單一整合網頁介面（`http://127.0.0.1:8766/`）**
  - **資產總覽（`/overview`）**：總餘額、消費／加值統計、分類分佈與機構同步狀態。
  - **帳戶（`/accounts`、`/accounts/<id>`）**：依銀行、證券、電子票證分組，再依機構細分（`.account-inst-group`），支援自訂排序、末五碼／前四後四遮罩與解鎖後一鍵複製完整號碼。
  - **明細（`/transactions`）**：提供全部、收入、支出、零值交易子分頁，動態計算各分類筆數與金額合計；「交易對象」欄整合主名稱與去重後副標（戶名／分店／路線／站點），「備註／附言」欄顯示原有備註與使用者備註，並對電子支付交易提供條件式「實際店家／實際據點」欄位。
  - **原始（`/raw`）**：永久保留原始同步紀錄、同步時間與唯一代碼／序號，方便稽核與比對。
  - **規則管理（`/rules`）**：管理使用者自訂分類規則（新增／修改／停用／刪除），以及檢視與停用／啟用 Python 內建唯讀規則；支援變更前影響預覽與一鍵套用至所有過往交易（保留手動覆寫）。
  - **憑證管理（`/vault`）**：內嵌 AES-256-GCM 憑證保險箱管理介面，含解鎖冷卻保護與閒置自動鎖定，解鎖後可同步標籤至帳戶名稱並支援複製完整卡號／帳號。

## 環境需求與安裝

- Python 3.14（或專案相容版本）
- 建議使用虛擬環境 `.venv`：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 快速開始

### 1. 啟動單一整合網頁伺服器

執行以下指令透過 `main.py` 啟動整合伺服器（`http://127.0.0.1:8766/`）：

```powershell
py -3.14 main.py --web
# 或測試模式（127.0.0.1:8767）
py -3.14 main.py --web-test
```

啟動後可先至 **`憑證管理`（`/vault`）** 建立主密碼並新增機構憑證；關閉伺服器時會自動清除記憶體中的解密金鑰。

### 2. 執行資料同步

```powershell
py -3.14 main.py
```

### 3. 修改分類規則後重新掃描資料庫

- **網頁操作**：修改 `core/categories.py` 並重啟伺服器後，至 **`規則管理`（`/rules`）** 點擊「預覽目前所有規則影響」，確認後點擊「套用至所有過往交易」。
- **命令列操作**：

```powershell
# 僅預覽變更筆數（不寫入）
py -3.14 -c "from core.db import preview_rules_application; p = preview_rules_application(); print('檢查:', p['total_checked'], '將變更:', p['changed_count'], '略過手動:', p['skipped_manual'])"

# 套用至所有未手動覆寫的過往交易
py -3.14 -c "from core.db import apply_rules_to_existing_transactions; print(apply_rules_to_existing_transactions())"
```

## 專案結構

```text
BankDataCollector/
├── main.py                  # 主同步流程入口（單一瀏覽器多分頁連續同步，結束立即關閉）
├── config/
│   ├── banks.json           # 37 家銀行代碼、全稱、簡稱與常見帳號長度
│   ├── categories.json      # 預設分類群組與關鍵字規則（MERCHANT_RULES 單一來源）
│   └── e_payments.json      # 電子支付業者對照表（387-397 專營＋808 兼營關鍵字）
├── core/
│   ├── config_store.py      # 讀取 config/*.json 基底設定
│   ├── categories.py        # 分類常數與規則載入器（讀取 config/categories.json）
│   ├── code_resolver.py     # YouBike／麥當勞／客運／超商代碼偵測與轉換（資料存 SQLite）
│   ├── db.py                # SQLite 資料庫層（Schema v4，含 account_key_hash、code_aliases 與稽核）
│   ├── migrations.py        # 集中式 PRAGMA user_version 遷移與升級前自動備份
│   ├── normalizer.py        # 交易正規化、去重雜湊與分類引擎
│   ├── transit.py           # 軌道、公車與 YouBike 站點解析及行程合併
│   ├── vault.py             # AES-256-GCM 憑證保險箱
│   └── institutions.py      # 機構代碼與欄位定義
├── crawlers/                # 各票證、銀行（054/700）與證券（9A00）爬蟲模組
├── tests/                   # pytest 單元與整合測試
├── tools/                   # 測試環境、seed 資料、帳戶去重合併與同步批次刪除工具
├── docs/                    # 詳細規格文件（DATABASE_SCHEMA.md, FEATURES.md, LLM_REBUILD_SPEC.md）
└── web/
    ├── dashboard.py         # 儀表板 HTML 組裝與圖表產生
    ├── dashboard_server.py  # 整合 Dashboard 與 Vault 的本機 HTTP 伺服器
    ├── vault_server.py      # 憑證保險箱 API 與樣板邏輯
    ├── templates/           # HTML 樣板（dashboard.html, vault.html）
    └── static/              # CSS 與 JS 靜態資源
```

## 設定與資料儲存原則

- **唯讀基準設定（`config/`）**：`banks.json`（銀行清單）、`categories.json`（預設分類群組與關鍵字規則）與 `e_payments.json`（電子支付業者清單與別稱關鍵字）隨 Git 版控。
- **使用者可編輯資料（SQLite `data/bank_collector.db`，Schema v4）**：分行（局號）、銀行帳號、YouBike 站點、麥當勞、公車、便利超商對照統一儲存於 `code_aliases` 與 `bank_counterparty_aliases`；分類群組存於 `categories.group_name`；備份時只需備份單一資料庫檔。
- **瀏覽器驅動程式**：由 Selenium Manager 自動管理，無需手動放置 `chromedriver-win64/`。

## 隱私與安全性說明

- 伺服器預設僅監聽本機 `127.0.0.1`，檢查 `Host` 標頭，並限制僅透過 `main.py` 啟動；所有異動類 API 皆受 CSRF Token 保護。
- 保險箱支援解鎖失敗冷卻與閒置自動鎖定，SQLite 啟用 `busy_timeout` 與索引最佳化。
- `data/`、`output/`、`.env`、`captcha.png` 與 `chromedriver-win64/` 已列入 `.gitignore`，請勿將資料庫檔案、主密碼或真實帳號／卡號提交至公開版本庫。

## 進階文件

- [資料庫結構與語意說明（docs/DATABASE_SCHEMA.md）](docs/DATABASE_SCHEMA.md)：SQLite Schema v4 ER 圖、欄位鍵值與外鍵約束。
- [功能總覽與明細拆解規格（docs/FEATURES.md）](docs/FEATURES.md)：整理中華郵政 v3 與京城銀行 054 拆解規則、電子票證解析與行程合併、電子支付條件式欄位、SQLite 統一對照表與 UI 排版規格。
- [LLM 專案重建技術規格（docs/LLM_REBUILD_SPEC.md）](docs/LLM_REBUILD_SPEC.md)：供任何 LLM 直接閱讀並重建等價系統之完整架構、資料表、正規表達式與 UI 合約。

## 授權

Copyright (C) 2026 TEMU2015

本專案採用 **GNU General Public License v3.0（GPL-3.0）** 授權條款；完整授權原文請參閱 [LICENSE](LICENSE)。

你可以在遵守 GPL-3.0 條款的前提下自由使用、修改與散佈本專案；任何基於本專案修改或衍生之作品，皆須同樣以 GPL-3.0（或更新版本）授權並公開原始碼。本軟體係依「現狀（AS IS）」提供，不附帶任何明示或默示擔保，使用風險由使用者自行承擔。