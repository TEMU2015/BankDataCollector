"""可重用的 Tkinter 人工驗證碼輸入介面模組。

輸入／輸出介面說明：
- 輸入（`CaptchaDialog` / `prompt_captcha_code`）：
  - `image_path: str | Path` — 已保存的驗證碼圖片路徑（Tcl/Tk 8.6+ 原生支援 PNG/GIF）。
  - `title: str` — 視窗標題（選填）。
  - `prompt_text: str` — 圖片上方的操作說明文字（選填）。
  - `hint_text: str` — 圖片或輸入框下方的補充提示，例如區分大小寫（選填）。
  - `allow_manual_fallback: bool` — 是否顯示「改用瀏覽器手動」按鈕（預設 `True`）。
  - `topmost: bool` — 是否保持視窗置頂（預設 `True`）。
- 輸出（`CaptchaDialogResult`）：
  - `code: str` — 使用者輸入並去除前後空白的文字；未輸入或取消時為空字串 `""`。
  - `status: Literal["submitted", "manual_fallback", "cancelled"]` — 結束動作狀態。
  - `submitted: bool`（property）— 是否成功輸入非空驗證碼並按下送出。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

DialogStatus = Literal["submitted", "manual_fallback", "cancelled"]


@dataclass(frozen=True)
class CaptchaDialogResult:
    """人工驗證碼對話框的回傳結果物件。"""

    code: str
    status: DialogStatus

    @property
    def submitted(self) -> bool:
        """使用者是否輸入了非空驗證碼並確認送出。"""
        return self.status == "submitted" and bool(self.code)


class CaptchaDialog:
    """單一置頂 Tkinter 視窗：同步顯示驗證碼圖片與文字輸入框。"""

    def __init__(
        self,
        image_path: str | Path,
        *,
        title: str = "驗證碼人工確認",
        prompt_text: str = "請輸入下方驗證碼後按 Enter（留白關閉則改在瀏覽器手動輸入）",
        hint_text: str = "",
        allow_manual_fallback: bool = True,
        topmost: bool = True,
    ) -> None:
        self.image_path = Path(image_path).resolve()
        self.title = title
        self.prompt_text = prompt_text
        self.hint_text = hint_text
        self.allow_manual_fallback = allow_manual_fallback
        self.topmost = topmost

    def show(self) -> CaptchaDialogResult:
        """開啟視窗並阻塞等待使用者操作，最後回傳 `CaptchaDialogResult`。"""
        if not self.image_path.exists():
            raise FileNotFoundError(f"找不到驗證碼圖片：{self.image_path}")

        import tkinter as tk

        outcome: dict[str, str] = {"code": "", "status": "cancelled"}

        root = tk.Tk()
        root.title(self.title)
        root.resizable(False, False)
        if self.topmost:
            root.attributes("-topmost", True)

        frame = tk.Frame(root, padx=22, pady=18)
        frame.pack()

        tk.Label(
            frame,
            text=self.prompt_text,
            font=("Microsoft JhengHei", 10),
        ).pack(pady=(0, 10))

        # Tcl/Tk 8.6+ 原生支援 PNG；需保留 reference 避免圖片被垃圾回收。
        img = tk.PhotoImage(file=str(self.image_path))
        img_label = tk.Label(frame, image=img, relief="solid", bd=1, bg="white")
        img_label.image = img
        img_label.pack(pady=(0, 8 if self.hint_text else 12))

        if self.hint_text:
            tk.Label(
                frame,
                text=self.hint_text,
                font=("Microsoft JhengHei", 9),
                fg="#64748B",
            ).pack(pady=(0, 10))

        entry = tk.Entry(frame, font=("Consolas", 14), width=18, justify="center")
        entry.pack(pady=(0, 14))
        entry.focus_set()

        def submit(_event=None) -> None:
            code = entry.get().strip()
            if code:
                outcome["code"] = code
                outcome["status"] = "submitted"
            else:
                outcome["code"] = ""
                outcome["status"] = "manual_fallback" if self.allow_manual_fallback else "cancelled"
            root.destroy()

        def manual_fallback() -> None:
            outcome["code"] = ""
            outcome["status"] = "manual_fallback"
            root.destroy()

        def cancel(_event=None) -> None:
            outcome["code"] = ""
            outcome["status"] = "cancelled"
            root.destroy()

        btn_row = tk.Frame(frame)
        btn_row.pack()
        tk.Button(btn_row, text="送出 (Enter)", width=12, command=submit).pack(
            side="left", padx=6
        )
        if self.allow_manual_fallback:
            tk.Button(
                btn_row, text="改用瀏覽器手動", width=14, command=manual_fallback
            ).pack(side="left", padx=6)
        tk.Button(btn_row, text="取消 (Esc)", width=10, command=cancel).pack(
            side="left", padx=6
        )

        def _bring_to_front_and_focus() -> None:
            try:
                root.deiconify()
                root.lift()
                root.attributes("-topmost", True)
                root.focus_force()
                entry.focus_force()
                if not self.topmost:
                    root.after(150, lambda: root.attributes("-topmost", False))
            except Exception:
                pass
            # Windows：透過 Win32 API 強化奪回前景鍵盤焦點（避免仍停留在瀏覽器或終端機）
            try:
                import sys

                if sys.platform == "win32":
                    import ctypes

                    hwnd = root.winfo_id()
                    user32 = ctypes.windll.user32
                    parent = user32.GetParent(hwnd) or hwnd
                    user32.ShowWindow(parent, 5)  # SW_SHOW
                    user32.SetForegroundWindow(parent)
            except Exception:
                pass

        root.bind("<Return>", submit)
        root.bind("<Escape>", cancel)
        root.protocol("WM_DELETE_WINDOW", cancel)
        root.update_idletasks()
        root.after_idle(_bring_to_front_and_focus)
        root.after(120, _bring_to_front_and_focus)
        root.mainloop()

        return CaptchaDialogResult(
            code=outcome["code"],
            status=outcome["status"],  # type: ignore[arg-type]
        )


def prompt_captcha_code(
    image_path: str | Path,
    *,
    title: str = "驗證碼人工確認",
    prompt_text: str = "請輸入下方驗證碼後按 Enter（留白關閉則改在瀏覽器手動輸入）",
    hint_text: str = "",
    allow_manual_fallback: bool = True,
    topmost: bool = True,
) -> CaptchaDialogResult:
    """函式化捷徑介面：建立並顯示 `CaptchaDialog`，回傳 `CaptchaDialogResult`。"""
    return CaptchaDialog(
        image_path=image_path,
        title=title,
        prompt_text=prompt_text,
        hint_text=hint_text,
        allow_manual_fallback=allow_manual_fallback,
        topmost=topmost,
    ).show()


if __name__ == "__main__":
    sample_path = Path("captcha.png")
    if sample_path.exists():
        res = prompt_captcha_code(
            sample_path,
            title="CaptchaDialog 介面測試",
            hint_text="提示：這是獨立測試模式，不會連線至任何網站。",
        )
        print(f"回傳結果：{res} (submitted={res.submitted})")
    else:
        print("請先在目前目錄放置 captcha.png，或由其他模組匯入 prompt_captcha_code() 呼叫。")
