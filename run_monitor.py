"""打包成 exe 用的進入點（原始碼執行時也可用：python run_monitor.py）。"""
import sys
import traceback


def _show_error(detail: str) -> None:
    """exe 沒有命令視窗：啟動失敗時用訊息方塊顯示錯誤，並把完整內容寫到暫存資料夾。"""
    import ctypes
    import os
    import tempfile
    path = os.path.join(tempfile.gettempdir(), "電腦硬體監控工具_啟動失敗.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(detail)
    except OSError:
        path = ""
    last = detail.strip().splitlines()[-1] if detail.strip() else "未知錯誤"
    text = f"電腦硬體監控工具啟動失敗：\n\n{last}" + (f"\n\n完整錯誤內容已存到：\n{path}" if path else "")
    ctypes.windll.user32.MessageBoxW(None, text, "電腦硬體監控工具", 0x10 | 0x40000)   # MB_ICONERROR | MB_TOPMOST


if __name__ == "__main__":
    # exe（不帶命令視窗）與 pythonw（開機啟動）都沒有地方顯示錯誤，改用訊息方塊
    no_console = getattr(sys, "frozen", False) or sys.stderr is None
    try:
        from monitor.app import main
        main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        detail = traceback.format_exc()
        if no_console:
            _show_error(detail)
        else:
            traceback.print_exc()
        sys.exit(1)
