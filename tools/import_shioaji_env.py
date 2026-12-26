"""安全匯入永豐金證券 Shioaji 純帳務 .env 至 data/vault.db（AES-256-GCM 加密）。

使用方式：
    py -3.14 tools/import_shioaji_env.py path/to/your.env --label 主帳戶

安全原則：
- 僅讀取 API Key 與 Secret Key（支援 SJ_API_KEY/SJ_SEC_KEY、API_KEY/SECRET_KEY、SINOTRADE_API_KEY/SINOTRADE_SECRET_KEY）。
- 不匯入亦不使用 CA 憑證路徑與密碼（純帳務模式）。
- 永不在終端機輸出金鑰明文。
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from core.vault import DEFAULT_VAULT_PATH, EncryptedVault

_API_KEY_NAMES = ("SJ_API_KEY", "API_KEY", "SINOTRADE_API_KEY", "SHIOAJI_API_KEY")
_SECRET_KEY_NAMES = ("SJ_SEC_KEY", "SJ_SECRET_KEY", "SECRET_KEY", "SINOTRADE_SECRET_KEY", "SHIOAJI_SECRET_KEY")


def _parse_env(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def _pick(env_map: dict[str, str], keys: tuple[str, ...]) -> str:
    for k in keys:
        val = (env_map.get(k) or "").strip()
        if val:
            return val
    return ""


def main() -> None:
    parser = argparse.ArgumentParser(description="安全匯入永豐金證券純帳務 .env 至 data/vault.db")
    parser.add_argument("env_file", type=Path, help=".env 檔案路徑")
    parser.add_argument("--label", default="default", help="保險箱內的帳戶標籤（預設：default）")
    parser.add_argument("--vault", type=Path, default=DEFAULT_VAULT_PATH, help="保險箱資料庫路徑")
    args = parser.parse_args()

    if not args.env_file.is_file():
        raise SystemExit(f"找不到檔案：{args.env_file}")

    env_map = _parse_env(args.env_file)
    api_key = _pick(env_map, _API_KEY_NAMES)
    secret_key = _pick(env_map, _SECRET_KEY_NAMES)

    if not api_key or not secret_key:
        raise SystemExit(
            f"無法從 .env 找到 API Key 或 Secret Key。支援鍵名：{_API_KEY_NAMES} / {_SECRET_KEY_NAMES}"
        )

    vault = EncryptedVault(args.vault)
    master_pw = getpass.getpass("請輸入憑證保險箱主密碼（若尚未建立將直接以此密碼初始化）：")
    key = vault.unlock(master_pw)
    label = (args.label or "default").strip() or "default"

    vault.set_secret("9a00", "api_key", api_key, key, account_label=label)
    vault.set_secret("9a00", "secret_key", secret_key, key, account_label=label)
    print(f"已加密匯入 9A00 永豐金證券 [{label}] 之 API Key 與 Secret Key（已忽略任何 CA 憑證欄位）。")
    print("建議：確認匯入無誤後，可安全移除明文 .env 檔或移出專案目錄。")


if __name__ == "__main__":
    main()
