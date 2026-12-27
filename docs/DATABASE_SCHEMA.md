# 資料庫結構與語意說明（Schema v6）

> 最後更新：2026-12-27（UTC+8）

本專案使用本機 SQLite 資料庫，透過內建 `PRAGMA user_version` 管理版本，目前最新版本為 **`SCHEMA_VERSION = 6`**。所有版本升級與重建表邏輯皆集中於 `core/migrations.py`，並於升級既有資料庫前自動呼叫 `backup_database(..., tag="before_migrate_vN")` 建立備份。

## 1. 關聯圖（ER Diagram）

```mermaid
erDiagram
    institutions ||--o{ accounts : "institution_id"
    accounts ||--o| account_display_order : "account_id"
    accounts ||--o{ sync_logs : "account_id"
    accounts ||--o| e_ticket_cards : "account_id"
    accounts ||--o{ e_ticket_transactions : "account_id"
    accounts ||--o{ bank_transactions : "account_id"
    accounts ||--o{ securities_positions : "account_id"
    accounts ||--o{ securities_settlements : "account_id"
    accounts ||--o{ securities_profit_loss : "account_id"
    accounts ||--o{ securities_trades : "account_id"

    e_ticket_transactions ||--o| transaction_overrides : "tx_id"
    e_ticket_transactions ||--o{ transaction_edit_history : "tx_id"
    e_ticket_transactions ||--o{ trip_links : "entry_exit_tx_id"

    sync_logs ||--o{ e_ticket_transactions : "sync_log_id"
    sync_logs ||--o{ bank_transactions : "sync_log_id"
    sync_logs ||--o{ securities_positions : "sync_log_id"
    sync_logs ||--o{ securities_settlements : "sync_log_id"
    sync_logs ||--o{ securities_profit_loss : "sync_log_id"
    sync_logs ||--o{ securities_trades : "sync_log_id"

    e_ticket_transactions }o..o{ code_aliases : "display_resolve"
    bank_transactions }o..o{ bank_counterparty_aliases : "display_resolve"
    securities_positions }o..o| stock_name_map : "code"
    securities_trades }o..o| stock_name_map : "code"
    securities_profit_loss }o..o| stock_name_map : "code"
```

## 2. 各領域資料表語意與鍵值

### 主檔與同步紀錄
| 資料表 | 語意 | 主要鍵值與外鍵 |
| :--- | :--- | :--- |
| `institutions` | 金融機構主檔（銀行、郵局、證券、電子票證） | `PK(id)`、`UK(code)` |
| `accounts` | 使用者帳戶（`alias` 僅供顯示，不作為同一性依據；`account_key_hash` 為單向 SHA-256 指紋：空或 `TWD` 為 `SHA-256("{CODE}\|{digits}")`，非 `TWD` 為 `SHA-256("{CODE}\|{digits}\|{CURRENCY}")`；**完整帳號加密存於 `vault.db`，不存明文於 `accounts`**） | `PK(id)`、`FK(institution_id -> institutions.id)`、v6 **移除** `UK(institution_id, account_type, masked_no)`，改為部分唯一索引 `UNIQUE(institution_id, account_type, currency, account_key_hash) WHERE account_key_hash IS NOT NULL AND account_key_hash != ''` |
| `account_display_order` | 總覽頁帳戶卡片排序 | `PK/FK(account_id -> accounts.id)` |
| `sync_logs` | 每次同步的批次狀態與筆數紀錄 | `PK(id)`、`FK(account_id -> accounts.id)`（可為 NULL，例如整體失敗） |

### 電子票證領域
| 資料表 | 語意 | 主要鍵值與外鍵 |
| :--- | :--- | :--- |
| `e_ticket_cards` | 電子票證卡面屬性（記名、自動加值） | `PK/FK(account_id -> accounts.id)` |
| `e_ticket_transactions` | 原始電子票證交易明細（不可變原始層） | `PK(id)`、`UK(dedup_hash)`、`FK(account_id -> accounts.id)`、`FK(sync_log_id -> sync_logs.id) ON DELETE SET NULL` |
| `transaction_overrides` | 使用者手動覆寫電子票證顯示欄位（商戶、摘要、類別、meta） | `PK/FK(tx_id -> e_ticket_transactions.id)` |
| `transaction_edit_history` | 電子票證手動編輯稽核紀錄 | `PK(id)`、`FK(tx_id -> e_ticket_transactions.id)` |
| `trip_links` | 上下車配對關係（例如捷運／公車轉乘） | `PK(id)`、`UK(entry_tx_id, exit_tx_id)`、`FK(entry_tx_id, exit_tx_id -> e_ticket_transactions.id)` |
| `trip_link_history` | 行程配對異動／復原紀錄（保留歷史 ID，不設 FK） | `PK(id)` |

### 銀行／郵局領域
| 資料表 | 語意 | 主要鍵值與外鍵 |
| :--- | :--- | :--- |
| `bank_transactions` | 銀行／郵局交易明細（`dedup_hash` 僅由原始交易內容計算，v3 改為**單一帳戶內唯一**；v4 新增電子支付用 `actual_merchant` 與 `actual_branch` 欄位供登打實際消費店家與據點） | `PK(id)`、`UK(account_id, dedup_hash)`、`FK(account_id -> accounts.id)`、`FK(sync_log_id -> sync_logs.id) ON DELETE SET NULL` |
| `bank_counterparty_aliases` | 全局對方戶名與本人帳號規則（依銀行代碼＋帳號萬用字元於顯示時動態比對；v5 新增 `is_own_account`、`source_account_id`、`default_category`） | `PK(id)`、`UK(bank_code, account_pattern)` |

### 證券投資領域
| 資料表 | 語意 | 主要鍵值與外鍵 |
| :--- | :--- | :--- |
| `securities_positions` | 持股庫存最新快照 | `PK(id)`、`UK(account_id, code, cond)`、`FK(account_id -> accounts.id)`、`FK(sync_log_id -> sync_logs.id) ON DELETE SET NULL` |
| `securities_settlements` | 應收付交割款 | `PK(id)`、`UK(account_id, settle_day, slot)`、`FK(account_id -> accounts.id)`、`FK(sync_log_id -> sync_logs.id) ON DELETE SET NULL` |
| `securities_profit_loss` | 已實現損益紀錄 | `PK(id)`、`UK(dedup_hash)`、`FK(account_id -> accounts.id)`、`FK(sync_log_id -> sync_logs.id) ON DELETE SET NULL` |
| `securities_trades` | 成交明細紀錄 | `PK(id)`、`UK(dedup_hash)`、`FK(account_id -> accounts.id)`、`FK(sync_log_id -> sync_logs.id) ON DELETE SET NULL` |
| `stock_name_map` | 股票代號與中文名稱快取 | `PK(code)` |

### 規則與命名設定
| 資料表 | 語意 | 主要鍵值 |
| :--- | :--- | :--- |
| `categories` | 分類主檔與群組（`expense` / `income` / `transfer`） | `PK(id)`、`UK(name)` |
| `builtin_rule_states` | 內建商家分類規則啟用狀態 | `PK(rule_key)` |
| `custom_category_rules` | 使用者自訂分類規則 | `PK(id)` |
| `code_aliases` | 場站／門市代碼別名（`YOUBIKE`、`MCDONALDS`、`BUS`、`CONVENIENCE`），於顯示時動態解析 | `PK(namespace, code)` |

> 舊版停用的 `category_rules` 表已於 **v3** 遷移中移除；**v5** 新增 `bank_counterparty_aliases` 本人帳戶欄位（`is_own_account`、`source_account_id`、`default_category`）；**v6** 重建 `accounts` 表移除 `UNIQUE(institution_id, account_type, masked_no)` 並改以 `(institution_id, account_type, currency, account_key_hash)` 建立部分唯一索引。

## 3. 明細頁面與資料表對應

- **帳戶卡片總覽**：`accounts` JOIN `institutions`（含 `institution_code`），順序依 `account_display_order`；解鎖 Vault 後由伺服器補入解密後的完整帳號明碼。
- **電子票證明細**：`e_ticket_transactions` 原始列 → 套用 `code_aliases` 動態解析 → 再套用 `transaction_overrides`（優先權最高） → 配對 `trip_links`。
- **銀行／郵局明細**：`bank_transactions` 原始列 → 透過 `bank_counterparty_aliases` 並自動併入已同步銀行 `accounts`（含解鎖後 Vault 完整帳號）動態模糊比對戶名（命中本人帳戶時標記 `counterparty_is_own_account = True` 並對未分類交易預設為「帳戶互轉」/`is_internal_transfer = 1`） → 顯示原列 `user_note` 與 `category`。
- **證券投資明細**：`securities_positions` / `securities_settlements` / `securities_profit_loss` / `securities_trades` → 以 `code` 對應 `stock_name_map` 補齊股名。
