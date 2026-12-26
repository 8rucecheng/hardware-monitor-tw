"""PawnIO 驅動：偵測安裝狀態與一鍵安裝。

PawnIO 是 LibreHardwareMonitor 讀取 CPU 溫度、主機板風扇（Super I/O）所需的已簽章核心驅動。
Windows 不允許一般程式直接讀硬體暫存器，所以這部分一定要有驅動；本模組讓使用者不必自己去下載安裝。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import winreg

log = logging.getLogger("monitor")

SERVICE = "PawnIO"
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\PawnIO"
WINGET_ID = "namazso.PawnIO"
# 安裝時才從官方來源下載（作者允許散布未修改的安裝檔，但下載可確保取得官方簽章版本，也不會讓本程式變大）。
# 直接下載時固定使用 2.2.0（作者建議的版本），並核對官方公布的 SHA-256 與數位簽章；winget 則自行核對雜湊值。
SETUP_URL = "https://github.com/namazso/PawnIO.Setup/releases/download/2.2.0/PawnIO_setup.exe"
SETUP_SHA256 = "1f519a22e47187f70a1379a48ca604981c4fcf694f4e65b734aaa74a9fba3032"
SETUP_SIZE = 3_410_960
SIGNER = "O=namazso"          # 官方安裝檔的程式碼簽章主體：CN=namazso.eu, O=namazso
MIN_VERSION = (2, 0)          # 與 LibreHardwareMonitor 相同：低於 2.0 視為需要更新
NO_WINDOW = 0x08000000        # CREATE_NO_WINDOW

_advapi = ctypes.WinDLL("advapi32", use_last_error=True)


class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [("dwServiceType", wt.DWORD), ("dwCurrentState", wt.DWORD), ("dwControlsAccepted", wt.DWORD),
                ("dwWin32ExitCode", wt.DWORD), ("dwServiceSpecificExitCode", wt.DWORD),
                ("dwCheckPoint", wt.DWORD), ("dwWaitHint", wt.DWORD)]


_advapi.OpenSCManagerW.restype = wt.HANDLE
_advapi.OpenSCManagerW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.DWORD]
_advapi.OpenServiceW.restype = wt.HANDLE
_advapi.OpenServiceW.argtypes = [wt.HANDLE, wt.LPCWSTR, wt.DWORD]
_advapi.QueryServiceStatus.argtypes = [wt.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
_advapi.CloseServiceHandle.argtypes = [wt.HANDLE]

_STATES = {1: "已停止", 2: "啟動中", 3: "停止中", 4: "執行中", 5: "繼續中", 6: "暫停中", 7: "已暫停"}


def _service_state() -> str | None:
    """驅動服務狀態（不需系統管理員）；沒有這個服務時回傳 None。"""
    scm = _advapi.OpenSCManagerW(None, None, 0x0001)          # SC_MANAGER_CONNECT
    if not scm:
        return None
    try:
        svc = _advapi.OpenServiceW(scm, SERVICE, 0x0004)      # SERVICE_QUERY_STATUS
        if not svc:
            return None
        try:
            st = _SERVICE_STATUS()
            if not _advapi.QueryServiceStatus(svc, ctypes.byref(st)):
                return "未知"
            return _STATES.get(st.dwCurrentState, "未知")
        finally:
            _advapi.CloseServiceHandle(svc)
    finally:
        _advapi.CloseServiceHandle(scm)


def _installed_version() -> str | None:
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY, 0, winreg.KEY_READ | view) as k:
                return str(winreg.QueryValueEx(k, "DisplayVersion")[0])
        except OSError:
            continue
    return None


def _outdated(ver: str | None) -> bool:
    try:
        return ver is not None and tuple(int(x) for x in ver.split(".")[:2]) < MIN_VERSION
    except ValueError:
        return False


def status() -> dict:
    """{installed, version, service, outdated}：installed 以驅動服務存在為準（版本取自解除安裝登錄）。"""
    svc = _service_state()
    ver = _installed_version()
    return {"installed": svc is not None, "version": ver, "service": svc, "outdated": _outdated(ver)}


# ---------------------------------------------------------------- 一鍵安裝

def _winget() -> str | None:
    p = shutil.which("winget")
    if p:
        return p
    alias = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps", "winget.exe")
    return alias if os.path.exists(alias) else None


def verify_signature(path: str) -> tuple[bool, str]:
    """檢查 Authenticode 簽章：必須有效，且簽章者是 PawnIO 作者（namazso）。回傳 (是否通過, 簽章者)。"""
    lit = path.replace("'", "''")
    cmd = (f"$s = Get-AuthenticodeSignature -LiteralPath '{lit}'; "
           "[Console]::OutputEncoding = [Text.Encoding]::UTF8; '{0}|{1}' -f $s.Status, $s.SignerCertificate.Subject")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                       timeout=60, creationflags=NO_WINDOW)
    out = r.stdout.decode("utf-8", "ignore").strip()
    st, _, subject = out.partition("|")
    return st == "Valid" and SIGNER in subject, subject or st or "沒有簽章"


class Installer:
    """在背景執行安裝，前端輪詢 snapshot() 顯示進度。需要本程式以系統管理員執行（安裝驅動需要）。"""

    def __init__(self, bundled: str | None = None) -> None:
        self.bundled = bundled        # 隨程式打包的官方安裝檔（lib/pawnio/PawnIO_setup.exe）；有的話不需要網路
        self.lock = threading.Lock()
        self.state = "idle"           # idle / running / done / failed
        self.message = ""
        self.steps: list[str] = []

    def snapshot(self) -> dict:
        return {"state": self.state, "message": self.message, "steps": list(self.steps)}

    def start(self, on_done) -> dict:
        with self.lock:
            if self.state == "running":
                return {"ok": False, "message": "安裝已在進行中"}
            self.state, self.message, self.steps = "running", "", []
        threading.Thread(target=self._run, args=(on_done,), daemon=True, name="pawnio-install").start()
        return {"ok": True}

    def _step(self, msg: str) -> None:
        self.message = msg
        self.steps.append(msg)
        log.info("pawnio install: %s", msg)

    def _run(self, on_done) -> None:
        try:
            st0 = status()
            if st0["installed"] and not st0["outdated"]:
                self._step("PawnIO 已經安裝，不需要重新安裝。")
                self.state = "done"
                on_done()
                return
            # 順序：內建安裝檔（不需網路）→ winget → 從官方 GitHub 下載
            need = lambda: (not status()["installed"]) or status()["outdated"]  # noqa: E731
            ok, why = (self._via_bundled() if self.has_bundled() else (False, "沒有內建安裝檔"))
            if not ok and need():
                if self.has_bundled():
                    self._step(f"內建安裝檔無法安裝（{why}），改用 winget。")
                ok, why = self._via_winget()
            if not ok and need():
                self._step(f"winget 無法安裝（{why}），改從官方 GitHub 下載。")
                ok, why = self._via_download()
            st = status()
            if st["installed"] and not st["outdated"]:
                self.state = "done"
                self._step(f"安裝完成：PawnIO {st['version'] or ''}（驅動{st['service'] or ''}）。程式即將重新啟動以載入感測器。")
                on_done()
            else:
                self.state = "failed"
                self._step(f"安裝失敗：{why}")
        except Exception as e:  # noqa: BLE001
            log.exception("pawnio install failed")
            self.state = "failed"
            self._step(f"安裝失敗：{type(e).__name__}: {e}")

    def _via_winget(self) -> tuple[bool, str]:
        exe = _winget()
        if not exe:
            return False, "這台電腦沒有 winget"
        self._step("正在用 winget 安裝 PawnIO（從官方來源下載並核對雜湊值）…")
        r = subprocess.run([exe, "install", "--id", WINGET_ID, "-e", "--source", "winget", "--silent",
                            "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"],
                           capture_output=True, timeout=900, creationflags=NO_WINDOW)
        tail = r.stdout.decode("utf-8", "ignore").strip().splitlines()[-1:] or [""]
        log.info("pawnio winget rc=%s %s", r.returncode, tail[0][:200])
        return r.returncode == 0, f"代碼 {r.returncode & 0xFFFFFFFF:#x}" if r.returncode else ""

    def has_bundled(self) -> bool:
        return bool(self.bundled) and os.path.isfile(self.bundled)

    def _verify_and_run(self, path: str, what: str) -> tuple[bool, str]:
        """核對大小、SHA-256 與數位簽章，全部正確才以 -install -silent 執行。"""
        with open(path, "rb") as f:
            data = f.read()
        if len(data) != SETUP_SIZE or hashlib.sha256(data).hexdigest() != SETUP_SHA256:
            return False, f"{what}與官方公布的雜湊值不符，已停止安裝"
        ok, who = verify_signature(path)
        if not ok:
            return False, f"{what}數位簽章不符（{who}），已停止安裝"
        self._step("雜湊值與數位簽章正確（namazso），正在安裝驅動…")
        r = subprocess.run([path, "-install", "-silent"], capture_output=True, timeout=600, creationflags=NO_WINDOW)
        # 0＝成功、3010＝成功但需要重新開機、183＝已安裝相同版本
        if r.returncode in (0, 3010, 183):
            return True, "需要重新開機" if r.returncode == 3010 else ""
        return False, f"安裝程式回傳代碼 {r.returncode}"

    def _via_bundled(self) -> tuple[bool, str]:
        self._step("使用隨程式附帶的 PawnIO 2.2.0 官方安裝檔（不需網路）…")
        return self._verify_and_run(self.bundled, "內建安裝檔")

    def _via_download(self) -> tuple[bool, str]:
        path = os.path.join(tempfile.mkdtemp(prefix="pawnio_"), "PawnIO_setup.exe")
        try:
            self._step("正在從 github.com/namazso/PawnIO.Setup 下載官方安裝檔（2.2.0）…")
            req = urllib.request.Request(SETUP_URL, headers={"User-Agent": "hwmonitor"})
            with urllib.request.urlopen(req, timeout=120) as resp, open(path, "wb") as f:
                shutil.copyfileobj(resp, f)
            return self._verify_and_run(path, "下載的檔案")
        finally:
            shutil.rmtree(os.path.dirname(path), ignore_errors=True)
