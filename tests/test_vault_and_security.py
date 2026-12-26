"""EncryptedVault 加解密、原子重新命名與本機網頁安全防護測試。"""

from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from core.vault import EncryptedVault, VaultError
from web.vault_server import MAX_UNLOCK_FAILURES, _SessionState, _is_allowed_host


def test_vault_unlock_roundtrip_and_errors(tmp_path: Path) -> None:
    vault = EncryptedVault(tmp_path / "test_vault.db")
    with pytest.raises(VaultError):
        vault.unlock("")

    key = vault.unlock("StrongTestPass!2026")
    vault.set_secret("054", "id_no", "A000000001", key, account_label="主帳")
    vault.set_secret("054", "user_id", "demo_user", key, account_label="主帳")

    # 重新解鎖驗證密碼正確與錯誤
    key2 = vault.unlock("StrongTestPass!2026")
    assert vault.get_secret("054", "id_no", key2, account_label="主帳") == "A000000001"
    with pytest.raises(VaultError):
        vault.unlock("WrongPassword")

    # 刪除單一欄位
    assert vault.delete_secret("054", "user_id", account_label="主帳") is True
    assert vault.get_secret("054", "user_id", key2, account_label="主帳") is None


def test_vault_atomic_rename_and_conflict(tmp_path: Path) -> None:
    vault = EncryptedVault(tmp_path / "rename_vault.db")
    key = vault.unlock("RenameTestPass!2026")
    vault.set_secret("700", "id_no", "A000000002", key, account_label="舊名稱")
    vault.set_secret("700", "user_id", "postal_demo", key, account_label="舊名稱")
    vault.set_secret("700", "id_no", "B000000003", key, account_label="已存在")

    # 目標標籤衝突時必須失敗且保留原紀錄
    with pytest.raises(VaultError):
        vault.rename_account("700", "舊名稱", "已存在", key)
    assert vault.get_secret("700", "id_no", key, account_label="舊名稱") == "A000000002"

    # 正常重新命名
    renamed = vault.rename_account("700", "舊名稱", "新名稱", key)
    assert renamed == 2
    assert vault.get_secret("700", "id_no", key, account_label="舊名稱") is None
    assert vault.get_secret("700", "id_no", key, account_label="新名稱") == "A000000002"
    assert vault.get_secret("700", "user_id", key, account_label="新名稱") == "postal_demo"


def test_allowed_host_validation() -> None:
    assert _is_allowed_host("127.0.0.1:8766") is True
    assert _is_allowed_host("127.0.0.1") is True
    assert _is_allowed_host("localhost:8767") is True
    assert _is_allowed_host("[::1]:8766") is True
    assert _is_allowed_host("attacker.example.com") is False
    assert _is_allowed_host("127.0.0.1.evil.com") is False
    assert _is_allowed_host("") is False


def test_session_unlock_cooldown_and_idle_lock(tmp_path: Path) -> None:
    st = _SessionState(EncryptedVault(tmp_path / "sess_vault.db"))
    for _ in range(MAX_UNLOCK_FAILURES - 1):
        assert st.record_unlock_failure() == 0
        assert st.check_unlock_allowed() == 0

    cooldown = st.record_unlock_failure()
    assert cooldown > 0
    assert st.check_unlock_allowed() > 0

    # 成功解鎖後清除冷卻與計數
    st.set_key(b"k" * 32)
    assert st.unlocked is True
    assert st.check_unlock_allowed() == 0

    # 模擬閒置逾時自動清除金鑰
    st._last_active -= 3600
    assert st.unlocked is False
    assert st.get_key() is None
