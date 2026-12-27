"""可同步的加密 SQLite 憑證保險箱（AES-256-GCM + Scrypt 金鑰衍生）。

設計重點：
1. 單一檔案 `data/vault.db`，可直接透過 OneDrive / Google Drive / Syncthing 跨裝置同步。
2. 所有敏感欄位（卡號、身分證字號、使用者代號、密碼、生日月日、身分證末四碼）皆以主密碼透過
   Scrypt 衍生 256-bit 金鑰，並逐筆產生隨機 Nonce 以 AES-256-GCM 加密儲存。
3. 支援同一家機構儲存多筆資料（多張卡、多個帳戶），以 `(institution, account_label, field)`
   作為複合主鍵；未指定 `account_label` 時預設為 `'default'`，與既有 `main.py` 完全相容。
4. 舊版 `(institution, field)` 資料表會在首次連線時自動無痛升級，並保留舊 AAD 解密相容。
5. 相比 SQLCipher，採用 `sqlite3`（標準庫）＋ `cryptography`（預編譯 wheel），
   在 Windows Python 3.14 上免 C 編譯即可穩定安裝。

安裝依賴：
    py -3.14 -m pip install cryptography

常用指令：
    py -3.14 vault.py set icash card_no
    py -3.14 vault.py set icash id_no
    py -3.14 vault.py set icash card_no backup_card
    py -3.14 vault.py list
    py -3.14 vault.py delete icash card_no
"""

from __future__ import annotations

import getpass
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

DEFAULT_VAULT_PATH = Path("data") / "vault.db"
DEFAULT_ACCOUNT_LABEL = "default"
_VERIFIER_PLAINTEXT = b"BankDataCollector:VaultVerifier:v1"
_SALT_SIZE = 16
_NONCE_SIZE = 12


class VaultError(RuntimeError):
    """保險箱操作或主密碼驗證失敗。"""


def _derive_key(master_password: str, salt: bytes) -> bytes:
    """使用 Scrypt 從主密碼與 salt 衍生 32-byte（256-bit）AES 金鑰。"""
    kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1)
    return kdf.derive(master_password.encode("utf-8"))


def _normalize_account_label(account_label: str | None) -> str:
    label = (account_label or "").strip()
    return label if label else DEFAULT_ACCOUNT_LABEL


class EncryptedVault:
    """管理單一加密 SQLite 憑證資料庫（支援同機構多筆帳戶／卡片）。"""

    def __init__(self, db_path: str | Path = DEFAULT_VAULT_PATH) -> None:
        self.db_path = Path(db_path)

    def exists(self) -> bool:
        return self.db_path.exists()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000;")
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS vault_meta (
                key TEXT PRIMARY KEY,
                value BLOB NOT NULL
            )
            """
        )

        table_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='credentials'"
        ).fetchone()

        if table_exists is None:
            conn.execute(
                """
                CREATE TABLE credentials (
                    institution TEXT NOT NULL,
                    account_label TEXT NOT NULL DEFAULT 'default',
                    field TEXT NOT NULL,
                    nonce BLOB NOT NULL,
                    ciphertext BLOB NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (institution, account_label, field)
                )
                """
            )
            conn.commit()
            return

        # 檢查是否為舊版（無 account_label 欄位）並自動升級
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(credentials)").fetchall()
        }
        if "account_label" not in cols:
            conn.executescript(
                """
                ALTER TABLE credentials RENAME TO credentials_legacy;
                CREATE TABLE credentials (
                    institution TEXT NOT NULL,
                    account_label TEXT NOT NULL DEFAULT 'default',
                    field TEXT NOT NULL,
                    nonce BLOB NOT NULL,
                    ciphertext BLOB NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (institution, account_label, field)
                );
                INSERT INTO credentials (institution, account_label, field, nonce, ciphertext, updated_at)
                SELECT institution, 'default', field, nonce, ciphertext, updated_at
                FROM credentials_legacy;
                DROP TABLE credentials_legacy;
                """
            )
            conn.commit()

    def unlock(self, master_password: str) -> bytes:
        """初始化（首次使用）或驗證主密碼，回傳衍生出的 AES-256 金鑰。"""
        if not master_password:
            raise VaultError("主密碼不可為空。")

        with self._connect() as conn:
            self._ensure_schema(conn)
            salt_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'salt'"
            ).fetchone()
            ver_nonce_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'verifier_nonce'"
            ).fetchone()
            ver_ct_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'verifier_ciphertext'"
            ).fetchone()

            if salt_row is None or ver_nonce_row is None or ver_ct_row is None:
                salt = os.urandom(_SALT_SIZE)
                key = _derive_key(master_password, salt)
                nonce = os.urandom(_NONCE_SIZE)
                ct = AESGCM(key).encrypt(nonce, _VERIFIER_PLAINTEXT, None)
                conn.executemany(
                    "INSERT OR REPLACE INTO vault_meta (key, value) VALUES (?, ?)",
                    [
                        ("salt", salt),
                        ("verifier_nonce", nonce),
                        ("verifier_ciphertext", ct),
                    ],
                )
                conn.commit()
                return key

            salt = bytes(salt_row["value"])
            ver_nonce = bytes(ver_nonce_row["value"])
            ver_ct = bytes(ver_ct_row["value"])
            key = _derive_key(master_password, salt)
            try:
                plain = AESGCM(key).decrypt(ver_nonce, ver_ct, None)
            except InvalidTag as exc:
                raise VaultError("主密碼錯誤，無法解鎖憑證保險箱。") from exc
            if plain != _VERIFIER_PLAINTEXT:
                raise VaultError("憑證保險箱驗證失敗。")
            return key

    def set_secret(
        self,
        institution: str,
        field: str,
        value: str,
        key: bytes,
        account_label: str = DEFAULT_ACCOUNT_LABEL,
    ) -> None:
        """加密並儲存單一機構的帳戶／卡片欄位。"""
        inst = institution.strip().lower()
        fld = field.strip().lower()
        acct = _normalize_account_label(account_label)
        if not inst or not fld:
            raise VaultError("機構名稱與欄位名稱不可為空。")

        aad = f"{inst}:{acct}:{fld}".encode("utf-8")
        nonce = os.urandom(_NONCE_SIZE)
        ciphertext = AESGCM(key).encrypt(nonce, value.encode("utf-8"), aad)
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self._connect() as conn:
            self._ensure_schema(conn)
            conn.execute(
                """
                INSERT OR REPLACE INTO credentials
                    (institution, account_label, field, nonce, ciphertext, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (inst, acct, fld, nonce, ciphertext, now_iso),
            )
            conn.commit()

    def get_secret(
        self,
        institution: str,
        field: str,
        key: bytes,
        account_label: str = DEFAULT_ACCOUNT_LABEL,
    ) -> str | None:
        """解密並讀取單一機構欄位；不存在時回傳 None。"""
        inst = institution.strip().lower()
        fld = field.strip().lower()
        acct = _normalize_account_label(account_label)
        if not self.exists():
            return None

        with self._connect() as conn:
            self._ensure_schema(conn)
            row = conn.execute(
                """
                SELECT nonce, ciphertext FROM credentials
                WHERE institution = ? AND account_label = ? AND field = ?
                """,
                (inst, acct, fld),
            ).fetchone()
        if row is None:
            return None

        nonce = bytes(row["nonce"])
        ciphertext = bytes(row["ciphertext"])
        aesgcm = AESGCM(key)

        aad = f"{inst}:{acct}:{fld}".encode("utf-8")
        try:
            plaintext = aesgcm.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            # 向下相容舊版（升級前以 `inst:fld` 為 AAD 的 default 紀錄）
            if acct == DEFAULT_ACCOUNT_LABEL:
                legacy_aad = f"{inst}:{fld}".encode("utf-8")
                try:
                    plaintext = aesgcm.decrypt(nonce, ciphertext, legacy_aad)
                except InvalidTag:
                    raise VaultError(f"解密失敗：{inst}[{acct}].{fld}（資料可能損毀或遭竄改）。") from exc
            else:
                raise VaultError(f"解密失敗：{inst}[{acct}].{fld}（資料可能損毀或遭竄改）。") from exc
        return plaintext.decode("utf-8")

    def list_entries(self) -> list[tuple[str, str, str]]:
        """相容舊版介面：回傳 `(institution, field, updated_at)` 清單。"""
        return [(inst, fld, upd) for inst, _acct, fld, upd in self.list_entries_detailed()]

    def list_entries_detailed(self) -> list[tuple[str, str, str, str]]:
        """列出所有 `(institution, account_label, field, updated_at)`，不含任何明文內容。"""
        if not self.exists():
            return []
        with self._connect() as conn:
            self._ensure_schema(conn)
            rows = conn.execute(
                """
                SELECT institution, account_label, field, updated_at
                FROM credentials
                ORDER BY institution ASC, account_label ASC, field ASC
                """
            ).fetchall()
        return [
            (r["institution"], r["account_label"], r["field"], r["updated_at"])
            for r in rows
        ]

    def delete_secret(
        self,
        institution: str,
        field: str,
        account_label: str = DEFAULT_ACCOUNT_LABEL,
    ) -> bool:
        """刪除指定機構帳戶／卡片的單一欄位，回傳是否有刪除資料。"""
        if not self.exists():
            return False
        inst = institution.strip().lower()
        fld = field.strip().lower()
        acct = _normalize_account_label(account_label)
        with self._connect() as conn:
            self._ensure_schema(conn)
            cursor = conn.execute(
                """
                DELETE FROM credentials
                WHERE institution = ? AND account_label = ? AND field = ?
                """,
                (inst, acct, fld),
            )
            conn.commit()
            return cursor.rowcount > 0

    def rename_account(
        self,
        institution: str,
        old_label: str,
        new_label: str,
        key: bytes,
    ) -> int:
        """重新命名指定機構的帳戶／卡片標籤（以新 AAD 重新加密並刪除舊紀錄）。"""
        if not self.exists():
            raise VaultError("憑證保險箱尚未建立。")
        inst = institution.strip().lower()
        old_acct = _normalize_account_label(old_label)
        new_acct = _normalize_account_label(new_label)
        if not inst:
            raise VaultError("機構代碼不可為空。")
        if old_acct == new_acct:
            return 0

        entries = [
            (fld, upd)
            for e_inst, e_acct, fld, upd in self.list_entries_detailed()
            if e_inst == inst and e_acct == old_acct
        ]
        if not entries:
            raise VaultError(f"找不到要重新命名的資料：{inst} [{old_acct}]。")

        conflict = any(
            e_inst == inst and e_acct == new_acct
            for e_inst, e_acct, _fld, _upd in self.list_entries_detailed()
        )
        if conflict:
            raise VaultError(f"機構 {inst} 已存在標籤「{new_acct}」，請改用其他標籤名稱。")

        # 先全部解密再以新 AAD 重新加密寫入，確保任一筆失敗時不遺失舊資料
        decrypted: list[tuple[str, str]] = []
        for fld, _upd in entries:
            plain = self.get_secret(inst, fld, key, account_label=old_acct)
            if plain is not None:
                decrypted.append((fld, plain))

        now_iso = datetime.now().isoformat(timespec="seconds")
        aesgcm = AESGCM(key)
        with self._connect() as conn:
            self._ensure_schema(conn)
            for fld, plain in decrypted:
                aad = f"{inst}:{new_acct}:{fld}".encode("utf-8")
                nonce = os.urandom(_NONCE_SIZE)
                ct = aesgcm.encrypt(nonce, plain.encode("utf-8"), aad)
                conn.execute(
                    """
                    INSERT INTO credentials
                        (institution, account_label, field, nonce, ciphertext, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (inst, new_acct, fld, nonce, ct, now_iso),
                )
            conn.execute(
                "DELETE FROM credentials WHERE institution = ? AND account_label = ?",
                (inst, old_acct),
            )
            conn.commit()
        return len(decrypted)

    def delete_account(
        self,
        institution: str,
        account_label: str = DEFAULT_ACCOUNT_LABEL,
    ) -> int:
        """刪除指定機構單一帳戶／卡片的所有欄位，回傳刪除筆數。"""
        if not self.exists():
            return 0
        inst = institution.strip().lower()
        acct = _normalize_account_label(account_label)
        with self._connect() as conn:
            self._ensure_schema(conn)
            cursor = conn.execute(
                "DELETE FROM credentials WHERE institution = ? AND account_label = ?",
                (inst, acct),
            )
            conn.commit()
            return cursor.rowcount


def _cli() -> None:
    vault = EncryptedVault()
    args = sys.argv[1:]
    if not args or args[0] not in {"set", "list", "delete"}:
        print("用法：")
        print("  py -3.14 -m core.vault set <institution> <field> [account_label]")
        print("  py -3.14 -m core.vault list")
        print("  py -3.14 -m core.vault delete <institution> <field> [account_label]")
        print("\n範例：")
        print("  py -3.14 -m core.vault set icash card_no 主卡")
        print("  py -3.14 -m core.vault set icash id_no 主卡")
        print("  py -3.14 -m core.vault set 013 password 薪轉戶")
        return

    cmd = args[0]
    if cmd == "list":
        entries = vault.list_entries_detailed()
        if not entries:
            print("保險箱目前沒有任何憑證紀錄。")
            return
        print(f"保險箱位置：{vault.db_path.resolve()}")
        for inst, acct, fld, updated in entries:
            print(f"  - {inst} [{acct}].{fld}  (更新於 {updated})")
        return

    if len(args) < 3:
        print(f"錯誤：{cmd} 指令至少需要 <institution> 與 <field> 兩個參數。")
        return
    institution, field = args[1], args[2]
    account_label = args[3] if len(args) >= 4 else DEFAULT_ACCOUNT_LABEL

    if cmd == "delete":
        deleted = vault.delete_secret(institution, field, account_label)
        print("已刪除。" if deleted else "找不到指定欄位。")
        return

    # set
    is_new = not vault.exists()
    master_pw = getpass.getpass("設定主密碼：" if is_new else "請輸入主密碼：")
    if is_new:
        confirm = getpass.getpass("再次輸入主密碼確認：")
        if master_pw != confirm:
            print("兩次主密碼不一致，已取消。")
            return

    key = vault.unlock(master_pw)
    value = getpass.getpass(
        f"請輸入 [{institution} / {account_label} / {field}] 的值（輸入不會顯示）："
    ).strip()
    if not value:
        print("內容為空，已取消。")
        return

    vault.set_secret(institution, field, value, key, account_label=account_label)
    print(
        f"已加密儲存至 {vault.db_path.resolve()}："
        f"{institution.lower()}[{_normalize_account_label(account_label)}].{field.lower()}"
    )


def save_synced_bank_account_no(
    vault: EncryptedVault | None,
    key: bytes | None,
    inst_code: str,
    full_account_no: str,
    *,
    account_label: str = DEFAULT_ACCOUNT_LABEL,
    masked_no: str = "",
    currency: str = "TWD",
) -> bool:
    """將爬蟲同步到的完整銀行帳號加密存入 vault.db，不覆蓋登入憑證欄位。

    以獨立的 `account_label`（含幣別與遮罩尾碼／雜湊短碼）儲存 `account_no`，
    避免同一組網銀登入憑證底下有多個子帳戶時互相覆蓋。
    """
    if vault is None or key is None:
        return False
    digits = "".join(ch for ch in str(full_account_no or "") if ch.isdigit())
    code = str(inst_code or "").strip().lower()
    if not code or not digits:
        return False
    base = _normalize_account_label(account_label)
    cur = str(currency or "TWD").strip().upper() or "TWD"
    tail = digits[-5:] if len(digits) >= 5 else digits
    # 附加短雜湊避免同一登入者下有兩個相同尾碼帳號互相覆蓋
    import hashlib
    short_hash = hashlib.sha256(f"{code}|{digits}|{cur}".encode("utf-8")).hexdigest()[:6]
    per_acct_label = f"{base}::{cur}::{tail}_{short_hash}"
    vault.set_secret(code, "account_no", digits, key, account_label=per_acct_label)
    return True


if __name__ == "__main__":
    _cli()
