"""Windows API 輔助：系統管理員檢查／提權、PDH 效能計數器、裝置 IOCTL。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
pdh = ctypes.WinDLL("pdh")

INVALID_HANDLE_VALUE = wt.HANDLE(-1).value

kernel32.CreateFileW.restype = wt.HANDLE
kernel32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
kernel32.DeviceIoControl.restype = wt.BOOL
kernel32.DeviceIoControl.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD, wt.LPVOID, wt.DWORD,
                                     ctypes.POINTER(wt.DWORD), wt.LPVOID]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.OpenFileMappingW.restype = wt.HANDLE
kernel32.OpenFileMappingW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
kernel32.MapViewOfFile.restype = wt.LPVOID
kernel32.MapViewOfFile.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
kernel32.UnmapViewOfFile.argtypes = [wt.LPVOID]


# ---------------------------------------------------------------- 權限

def is_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wt.HWND),
        ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
        ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
        ("dwHotKey", wt.DWORD), ("hIconOrMonitor", wt.HANDLE), ("hProcess", wt.HANDLE),
    ]


def relaunch_elevated(args: list[str], cwd: str, show_console: bool = False) -> tuple[bool, str]:
    """以系統管理員身分重新啟動本程式（會跳出 UAC 視窗，由使用者決定）。

    原始碼執行時改用 pythonw（無視窗）；exe 版（1.9.3 起）本身就不帶命令視窗。要結束請按介面上的「結束程式」。
    """
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if not getattr(sys, "frozen", False) and os.path.exists(pyw):
        exe = pyw
    params = " ".join(f'"{a}"' if " " in a else a for a in args)
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = params
    info.lpDirectory = cwd
    info.nShow = 7 if show_console else 0   # SW_SHOWMINNOACTIVE / SW_HIDE
    ok = shell32.ShellExecuteExW(ctypes.byref(info))
    if not ok:
        err = ctypes.get_last_error()
        if err == 1223:
            return False, "使用者取消了 UAC 提權"
        return False, f"提權失敗（錯誤碼 {err}）"
    if info.hProcess:
        kernel32.CloseHandle(info.hProcess)
    return True, "已啟動系統管理員執行個體"


# ---------------------------------------------------------------- 以一般權限啟動程式
# 監控程式以系統管理員執行時（例如開機工作），直接開 Edge 會讓瀏覽器也變成系統管理員權限。
# 這裡借用桌面（explorer.exe）的一般權限權杖來啟動，讓開出的視窗維持一般權限。

class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
                ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
                ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
                ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
                ("hStdError", wt.HANDLE)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE), ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]


advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
advapi32.DuplicateTokenEx.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                      ctypes.POINTER(wt.HANDLE)]
advapi32.CreateProcessWithTokenW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPCWSTR, wt.LPWSTR, wt.DWORD, ctypes.c_void_p,
                                             wt.LPCWSTR, ctypes.POINTER(_STARTUPINFOW),
                                             ctypes.POINTER(_PROCESS_INFORMATION)]
advapi32.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetShellWindow.restype = wt.HWND
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]


kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]


def launch_unelevated(cmdline: str, wait_ms: int = 0, hidden: bool = False):
    """以桌面的一般權限啟動命令列。

    wait_ms=0：不等待，成功回傳 True；wait_ms>0：等程式結束並回傳結束代碼（逾時回傳 None）。
    失敗時回傳 False（呼叫端可改用一般方式啟動）。
    """
    shell = _user32.GetShellWindow()
    if not shell:
        return False
    pid = wt.DWORD()
    _user32.GetWindowThreadProcessId(shell, ctypes.byref(pid))
    hproc = kernel32.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not hproc:
        return False
    htok, hdup = wt.HANDLE(), wt.HANDLE()
    try:
        if not advapi32.OpenProcessToken(hproc, 0x0002, ctypes.byref(htok)):   # TOKEN_DUPLICATE
            return False
        # TOKEN_QUERY | ASSIGN_PRIMARY | DUPLICATE | ADJUST_DEFAULT | ADJUST_SESSIONID；SecurityImpersonation, TokenPrimary
        if not advapi32.DuplicateTokenEx(htok, 0x0008 | 0x0001 | 0x0002 | 0x0080 | 0x0100, None, 2, 1, ctypes.byref(hdup)):
            return False
        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(si)
        pi = _PROCESS_INFORMATION()
        buf = ctypes.create_unicode_buffer(cmdline)
        flags = 0x08000000 if hidden else 0   # CREATE_NO_WINDOW
        if not advapi32.CreateProcessWithTokenW(hdup, 0, None, buf, flags, None, None, ctypes.byref(si), ctypes.byref(pi)):
            return False
        try:
            if wait_ms <= 0:
                return True
            if kernel32.WaitForSingleObject(pi.hProcess, wait_ms) != 0:
                return None
            code = wt.DWORD()
            kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
            return code.value
        finally:
            kernel32.CloseHandle(pi.hThread)
            kernel32.CloseHandle(pi.hProcess)
    finally:
        for h in (hdup, htok):
            if h:
                kernel32.CloseHandle(h)
        kernel32.CloseHandle(hproc)


def process_elevated(pid: int) -> bool | None:
    """該程序是否以系統管理員權限（已提權）執行；無法判斷時回傳 None。"""
    hproc = kernel32.OpenProcess(0x1000, False, pid)
    if not hproc:
        return None
    htok = wt.HANDLE()
    try:
        if not advapi32.OpenProcessToken(hproc, 0x0008, ctypes.byref(htok)):   # TOKEN_QUERY
            return None
        val, ret = wt.DWORD(), wt.DWORD()
        if not advapi32.GetTokenInformation(htok, 20, ctypes.byref(val), 4, ctypes.byref(ret)):   # TokenElevation
            return None
        return bool(val.value)
    finally:
        if htok:
            kernel32.CloseHandle(htok)
        kernel32.CloseHandle(hproc)


# ---------------------------------------------------------------- 視窗：一律在最上層
# 網頁本身無法把視窗設為最上層，因此由後端以 Win32 API 對顯示本頁的瀏覽器視窗設定 HWND_TOPMOST。

user32 = ctypes.WinDLL("user32", use_last_error=True)
_WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [_WNDENUMPROC, wt.LPARAM]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]

HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
GWL_EXSTYLE, WS_EX_TOPMOST = -20, 0x00000008


def find_windows_by_title(fragment: str) -> list[tuple[int, str]]:
    """列出標題含有 fragment 的可見頂層視窗。"""
    found: list[tuple[int, str]] = []

    def cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if fragment in buf.value:
                    found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(_WNDENUMPROC(cb), 0)
    return found


def set_topmost(hwnd: int, on: bool) -> bool:
    ok = user32.SetWindowPos(hwnd, HWND_TOPMOST if on else HWND_NOTOPMOST, 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    return bool(ok)


def is_topmost(hwnd: int) -> bool:
    return bool(user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)


user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.GetForegroundWindow.restype = wt.HWND
user32.IsHungAppWindow.argtypes = [wt.HWND]


def force_topmost(hwnd: int) -> str | None:
    """設定置頂並確認；剛登入 Windows 時一般做法偶爾會被系統拒絕（持續數分鐘），依序改用其他做法。

    回傳成功的做法，都不行時回傳 None。
    """
    if set_topmost(hwnd, True) and is_topmost(hwnd):
        return "direct"
    set_topmost(hwnd, False)
    if set_topmost(hwnd, True) and is_topmost(hwnd):
        return "toggle"
    # 排在一個「建立時就置頂」的視窗後面，會成為置頂視窗（輔助視窗不可見，用完立即關閉）
    helper = user32.CreateWindowExW(WS_EX_TOPMOST | 0x80 | 0x08000000, "Static", None, 0x80000000,   # TOOLWINDOW | NOACTIVATE, WS_POPUP
                                    0, 0, 1, 1, None, None, None, None)
    if helper:
        try:
            user32.SetWindowPos(hwnd, helper, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        finally:
            user32.DestroyWindow(helper)
        if is_topmost(hwnd):
            return "helper"
    return None


def topmost_diag(hwnd: int) -> str:
    """置頂失敗時寫入記錄的狀況，供日後找原因。"""
    ctypes.set_last_error(0)
    ret = set_topmost(hwnd, True)
    err = ctypes.get_last_error()
    fg = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(64)
    if fg:
        user32.GetClassNameW(wt.HWND(fg), buf, 64)
    return (f"ret={ret} err={err} exstyle=0x{user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF:08X} "
            f"hung={bool(user32.IsHungAppWindow(hwnd))} foreground={'self' if fg == hwnd else buf.value or 'none'}")


# ---- 視窗透明度（WS_EX_LAYERED + SetLayeredWindowAttributes；由系統合成，網頁照常繪製）
WS_EX_LAYERED, LWA_ALPHA = 0x00080000, 0x2
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, ctypes.c_ubyte, wt.DWORD]
user32.RedrawWindow.argtypes = [wt.HWND, ctypes.c_void_p, wt.HRGN, wt.UINT]


def set_window_alpha(hwnd, alpha: int) -> bool:
    """設定整個視窗的不透明度（0～255）。255 = 完全不透明：移除 WS_EX_LAYERED，視窗回到原本的狀態。"""
    alpha = max(0, min(255, int(alpha)))
    ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    if alpha >= 255:
        if ex & WS_EX_LAYERED:
            user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
            user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex & ~WS_EX_LAYERED)
            # 移除 layered 後請視窗整個重畫（RDW_ERASE | RDW_INVALIDATE | RDW_FRAME | RDW_ALLCHILDREN）
            user32.RedrawWindow(hwnd, None, None, 0x0004 | 0x0001 | 0x0400 | 0x0080)
        return True
    if not ex & WS_EX_LAYERED:
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
    return bool(user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA))


# ---- 視窗位置（後端以實體像素操作；程式啟動時設為 Per-Monitor DPI 感知，座標才會一致）
user32.IsWindow.argtypes = [wt.HWND]
user32.IsIconic.argtypes = [wt.HWND]
user32.IsZoomed.argtypes = [wt.HWND]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
try:
    user32.GetDpiForWindow.argtypes = [wt.HWND]
    user32.GetDpiForWindow.restype = wt.UINT
except AttributeError:
    pass


def set_dpi_aware() -> None:
    """讓本程式以實體像素取得／設定其他視窗的位置（必須在建立任何視窗前呼叫）。"""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # PER_MONITOR_AWARE_V2
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            pass


def is_window(hwnd) -> bool:
    return bool(hwnd) and bool(user32.IsWindow(hwnd))


def window_rect(hwnd) -> list[int] | None:
    r = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return [r.left, r.top, r.right - r.left, r.bottom - r.top]


def window_state(hwnd) -> str:
    if user32.IsIconic(hwnd):
        return "minimized"
    if user32.IsZoomed(hwnd):
        return "maximized"
    return "normal"


def window_scale(hwnd) -> float:
    try:
        return max(1.0, user32.GetDpiForWindow(hwnd) / 96.0)
    except Exception:  # noqa: BLE001
        return 1.0


def move_window(hwnd, x: int, y: int, w: int, h: int) -> bool:
    if window_state(hwnd) != "normal":
        user32.ShowWindow(hwnd, 9)   # SW_RESTORE
    return bool(user32.SetWindowPos(hwnd, None, int(x), int(y), int(w), int(h), 0x0004 | 0x0010))  # NOZORDER|NOACTIVATE


def maximize_window(hwnd) -> bool:
    return bool(user32.ShowWindow(hwnd, 3))   # SW_MAXIMIZE


user32.MonitorFromRect.restype = wt.HANDLE
user32.MonitorFromRect.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(_MONITORINFO)]


def work_area(x: int, y: int, w: int, h: int) -> tuple[int, int, int, int] | None:
    """矩形所在（或最接近）螢幕的工作區域（扣除工作列），回傳 (左, 上, 右, 下)，實體像素。"""
    r = wt.RECT(int(x), int(y), int(x) + max(1, int(w)), int(y) + max(1, int(h)))
    mon = user32.MonitorFromRect(ctypes.byref(r), 2)   # MONITOR_DEFAULTTONEAREST
    if not mon:
        return None
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return None
    return mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom


def fit_in_work_area(x: int, y: int, w: int, h: int, off=(0, 0, 0, 0)) -> tuple[int, int, int, int]:
    """把視窗矩形限制在所在螢幕的工作區域內：太大就縮小，超出下緣或右緣就往上／往左移。

    off：隱形框線寬度（frame_offsets），以「看得到的邊框」為準，貼齊螢幕邊緣的視窗不會被往內推。
    """
    l, t, r, b = off
    vx, vy, vw, vh = int(x) + l, int(y) + t, int(w) - l - r, int(h) - t - b
    wa = work_area(vx, vy, vw, vh)
    if not wa:
        return int(x), int(y), int(w), int(h)
    left, top, right, bottom = wa
    vw, vh = min(vw, right - left), min(vh, bottom - top)
    vx = max(left, min(vx, right - vw))
    vy = max(top, min(vy, bottom - vh))
    return vx - l, vy - t, vw + l + r, vh + t + b


# ---------------------------------------------------------------- 視窗邊緣磁吸

dwmapi = ctypes.WinDLL("dwmapi")
dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]


def frame_offsets(hwnd) -> tuple[int, int, int, int]:
    """Windows 10/11 的視窗外圍有看不見的調整框線（GetWindowRect 會算進去）。

    回傳 (左, 上, 右, 下) 隱形框線的寬度（實體像素），用來讓「看得到的邊框」剛好貼齊螢幕邊緣。
    """
    r = window_rect(hwnd)
    v = wt.RECT()
    if not r or dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(v), ctypes.sizeof(v)) != 0:   # DWMWA_EXTENDED_FRAME_BOUNDS
        return 0, 0, 0, 0
    off = (v.left - r[0], v.top - r[1], r[0] + r[2] - v.right, r[1] + r[3] - v.bottom)
    return off if all(0 <= o <= 40 for o in off) else (0, 0, 0, 0)


def set_window_pos(hwnd, x: int, y: int) -> bool:
    """只移動位置（不改大小、不改疊放順序、不搶焦點）。"""
    return bool(user32.SetWindowPos(hwnd, None, int(x), int(y), 0, 0, 0x0001 | 0x0004 | 0x0010))


winmm = ctypes.WinDLL("winmm")


class fine_timer:
    """動畫期間把系統計時器精度調到 1 ms（time.sleep 預設約 15 ms 一格，動畫會一頓一頓）。"""

    def __enter__(self):
        winmm.timeBeginPeriod(1)
        return self

    def __exit__(self, *exc):
        winmm.timeEndPeriod(1)


_WINEVENTPROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)
user32.SetWinEventHook.restype = wt.HANDLE
user32.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, _WINEVENTPROC, wt.DWORD, wt.DWORD, wt.DWORD]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]


user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.MsgWaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.c_void_p, wt.BOOL, wt.DWORD, wt.DWORD]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short


def window_pid(hwnd) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def mouse_button_down() -> bool:
    """主要滑鼠按鍵（左鍵；左右鍵對調時為右鍵）目前是否按著。"""
    vk = 0x02 if user32.GetSystemMetrics(23) else 0x01   # SM_SWAPBUTTON
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class LocationWatcher:
    """監看指定視窗所屬程序內的視窗位置變化（EVENT_OBJECT_LOCATIONCHANGE）。

    程序外勾子（不需注入其他程式），只勾指定的程序；在專用執行緒上處理訊息，回呼 callback(hwnd)。
    """

    def __init__(self, callback) -> None:
        import queue
        import threading
        self.callback = callback
        self.pids: set[int] = set()
        self.pending = queue.Queue()
        threading.Thread(target=self._run, daemon=True, name="location-watch").start()

    def watch(self, hwnd) -> None:
        pid = window_pid(hwnd)
        if pid and pid not in self.pids:
            self.pids.add(pid)
            self.pending.put(pid)

    def _run(self) -> None:
        def cb(_hook, _event, hwnd, id_object, _id_child, _thread, _time):
            if id_object == 0 and hwnd:      # 只處理視窗本身（OBJID_WINDOW）
                try:
                    self.callback(hwnd)
                except Exception:  # noqa: BLE001 — 回呼裡的錯誤不能讓勾子停擺
                    pass

        self._proc = _WINEVENTPROC(cb)       # 保留參照，避免被回收
        self._hooks = []
        msg = wt.MSG()
        while True:
            while not self.pending.empty():
                pid = self.pending.get()
                hook = user32.SetWinEventHook(0x800B, 0x800B, None, self._proc, pid, 0, 0x0000)   # WINEVENT_OUTOFCONTEXT
                if hook:
                    self._hooks.append(hook)
            user32.MsgWaitForMultipleObjects(0, None, False, 100, 0x04FF)   # 等訊息（最多 100 ms），QS_ALLINPUT
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):     # PM_REMOVE
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))


def rect_visible(x: int, y: int, w: int, h: int) -> bool:
    """視窗的標題列附近是否落在某個螢幕上（避免記住的位置在已拔掉的螢幕上，開出看不到的視窗）。"""
    r = wt.RECT(int(x) + 20, int(y), int(x) + max(60, int(w) - 20), int(y) + 40)
    return bool(user32.MonitorFromRect(ctypes.byref(r), 0))   # MONITOR_DEFAULTTONULL


kernel32.GetConsoleWindow.restype = wt.HWND
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]


def minimize_console() -> None:
    """把本程式的命令視窗縮到工作列（沒有命令視窗時不做事）。"""
    h = kernel32.GetConsoleWindow()
    if h:
        user32.ShowWindow(h, 6)   # SW_MINIMIZE


# ---------------------------------------------------------------- 裝置 IOCTL

def open_device(path: str, access: int = 0):
    h = kernel32.CreateFileW(path, access, 3, None, 3, 0, None)  # FILE_SHARE_READ|WRITE, OPEN_EXISTING
    if h in (None, INVALID_HANDLE_VALUE):
        return None
    return h


def close_handle(h) -> None:
    if h:
        kernel32.CloseHandle(h)


def ioctl(h, code: int, inbuf: bytes, out_size: int) -> bytes | None:
    size = max(len(inbuf), out_size)
    buf = ctypes.create_string_buffer(inbuf, size)
    ret = wt.DWORD()
    ok = kernel32.DeviceIoControl(h, code, buf, len(inbuf), buf, size, ctypes.byref(ret), None)
    if not ok:
        return None
    return buf.raw[: ret.value]


# ---------------------------------------------------------------- PDH 效能計數器

PDH_FMT_DOUBLE = 0x00000200
PDH_FMT_NOCAP100 = 0x00008000
PDH_MORE_DATA = 0x800007D2


class _FmtValue(ctypes.Structure):
    _fields_ = [("CStatus", wt.DWORD), ("doubleValue", ctypes.c_double)]


class _FmtItem(ctypes.Structure):
    _fields_ = [("szName", wt.LPWSTR), ("FmtValue", _FmtValue)]


pdh.PdhOpenQueryW.argtypes = [wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wt.HANDLE)]
pdh.PdhAddEnglishCounterW.argtypes = [wt.HANDLE, wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wt.HANDLE)]
pdh.PdhCollectQueryData.argtypes = [wt.HANDLE]
pdh.PdhGetFormattedCounterArrayW.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                              ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
pdh.PdhGetFormattedCounterValue.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                             ctypes.POINTER(_FmtValue)]
pdh.PdhCloseQuery.argtypes = [wt.HANDLE]
for _f in (pdh.PdhOpenQueryW, pdh.PdhAddEnglishCounterW, pdh.PdhCollectQueryData,
           pdh.PdhGetFormattedCounterArrayW, pdh.PdhGetFormattedCounterValue, pdh.PdhCloseQuery):
    _f.restype = wt.DWORD


class PdhQuery:
    """一組 PDH 計數器（使用英文路徑，可在中文版 Windows 運作）。"""

    def __init__(self) -> None:
        self.h = wt.HANDLE()
        st = pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.h))
        if st != 0:
            raise OSError(f"PdhOpenQuery 失敗 0x{st:08X}")
        self.counters: dict[str, tuple[wt.HANDLE, bool, bool]] = {}

    def add(self, key: str, path: str, wildcard: bool = False, nocap: bool = False) -> bool:
        hc = wt.HANDLE()
        st = pdh.PdhAddEnglishCounterW(self.h, path, 0, ctypes.byref(hc))
        if st != 0:
            return False
        self.counters[key] = (hc, wildcard, nocap)
        return True

    def collect(self) -> None:
        pdh.PdhCollectQueryData(self.h)

    def value(self, key: str) -> float | None:
        c = self.counters.get(key)
        if not c:
            return None
        hc, _, nocap = c
        v = _FmtValue()
        fmt = PDH_FMT_DOUBLE | (PDH_FMT_NOCAP100 if nocap else 0)
        st = pdh.PdhGetFormattedCounterValue(hc, fmt, None, ctypes.byref(v))
        if st != 0 or v.CStatus not in (0, 1):
            return None
        return v.doubleValue

    def array(self, key: str) -> dict[str, float]:
        c = self.counters.get(key)
        if not c:
            return {}
        hc, _, nocap = c
        fmt = PDH_FMT_DOUBLE | (PDH_FMT_NOCAP100 if nocap else 0)
        size = wt.DWORD(0)
        count = wt.DWORD(0)
        st = pdh.PdhGetFormattedCounterArrayW(hc, fmt, ctypes.byref(size), ctypes.byref(count), None)
        if st != PDH_MORE_DATA or size.value == 0:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        st = pdh.PdhGetFormattedCounterArrayW(hc, fmt, ctypes.byref(size), ctypes.byref(count), buf)
        if st != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_FmtItem))
        out: dict[str, float] = {}
        for i in range(count.value):
            it = items[i]
            if it.FmtValue.CStatus in (0, 1):
                name = it.szName or ""
                # 同名執行個體（如多個 Process）累加
                out[name] = out.get(name, 0.0) + it.FmtValue.doubleValue
        return out

    def close(self) -> None:
        if self.h:
            pdh.PdhCloseQuery(self.h)
            self.h = None
