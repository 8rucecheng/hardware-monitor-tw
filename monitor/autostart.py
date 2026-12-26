"""開機啟動，兩種方式：

1. 一般權限：目前使用者的 Windows「啟動」登錄項（不需要系統管理員權限）
   HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
2. 系統管理員權限：Windows 工作排程器的「登入時」工作，勾選「以最高權限執行」，
   登入時直接以系統管理員權限啟動、不跳出 UAC 確認（LibreHardwareMonitor 需要）。
   建立／刪除這個工作本身需要系統管理員權限。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import winreg
from xml.sax.saxutils import escape

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "電腦硬體監控工具"
TASK_NAME = "電腦硬體監控工具"
LEGACY_NAMES = ("電腦狀態監控",)   # 1.10.3 改名前使用的名稱：讀取時一併認得，啟動時搬到新名稱（migrate_legacy）
NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- 一般權限：登錄項
# 注意：若本程式是從 MSIX 封裝的應用程式（例如某些桌面 App）裡啟動，HKCU 的讀寫會被 Windows 虛擬化到該 App 自己的
# 私有登錄區，登入時不會生效。一般從檔案總管、start.bat、exe 或開機啟動執行時沒有這個問題。

def _read_value(name: str) -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            value, _ = winreg.QueryValueEx(k, name)
            return str(value)
    except OSError:
        return None


def _delete_value(name: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def read() -> str | None:
    """目前登錄的啟動命令（新名稱優先，也認得改名前的舊名稱）；未設定時為 None。"""
    for name in (VALUE_NAME, *LEGACY_NAMES):
        value = _read_value(name)
        if value is not None:
            return value
    return None


def enable(command: str) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, command)
    for name in LEGACY_NAMES:
        _delete_value(name)


def disable() -> None:
    for name in (VALUE_NAME, *LEGACY_NAMES):
        _delete_value(name)


# ---------------------------------------------------------------- 系統管理員權限：工作排程器
def _current_user() -> str:
    dom, user = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    return f"{dom}\\{user}" if dom else user


def _ps_names() -> str:
    return ",".join(f"'{n}'" for n in (TASK_NAME, *LEGACY_NAMES))


def task_read() -> dict | None:
    """回傳工作的命令資訊（新名稱優先，也認得改名前的舊名稱；name 為找到的工作名稱）；
    不存在時回傳 None；存在但沒有權限讀取時回傳 {"unreadable": True}。"""
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ErrorActionPreference='Stop'; $t = $null; $err = $null;"
        f" foreach ($n in @({_ps_names()})) {{"
        "   try { $t = Get-ScheduledTask -TaskPath '\\' -TaskName $n; break }"
        "   catch { if ($_.Exception.Message -notmatch 'No MSFT_ScheduledTask|找不到|not found') { $err = $_.Exception.Message } } };"
        " if (-not $t) { if ($err) { 'ERR:' + $err } else { 'NONE' }; exit 0 };"
        " $a = $t.Actions | Select-Object -First 1;"
        " @{ name = $t.TaskName; execute = $a.Execute; arguments = $a.Arguments; workdir = $a.WorkingDirectory;"
        "    runlevel = [string]$t.Principal.RunLevel; state = [string]$t.State } | ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", script], capture_output=True, timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return {"unreadable": True}
    out = r.stdout.decode("utf-8", "replace").strip()
    if out == "NONE" or not out:
        return None
    if out.startswith("ERR:"):
        return {"unreadable": True, "message": out[4:]}
    try:
        return json.loads(out)
    except ValueError:
        return {"unreadable": True}


def task_create(execute: str, arguments: str, workdir: str) -> tuple[bool, str]:
    """建立（或覆蓋）登入時以最高權限執行的工作。需要系統管理員權限。"""
    user = escape(_current_user())
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>電腦硬體監控工具：登入時以系統管理員權限啟動（LibreHardwareMonitor 需要），由監控程式的「開機啟動」設定建立。</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId><Delay>PT5S</Delay></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(execute)}</Command><Arguments>{escape(arguments)}</Arguments><WorkingDirectory>{escape(workdir)}</WorkingDirectory></Exec>
  </Actions>
</Task>
"""
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-16") as f:
            f.write(xml)
        r = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", path, "/F"],
                           capture_output=True, timeout=30, creationflags=NO_WINDOW)
        msg = (r.stdout or r.stderr).decode("mbcs", "replace").strip()
        if r.returncode == 0:
            for name in LEGACY_NAMES:          # 改名前建立的工作：新的建好後移除，避免登入時啟動兩次
                _schtasks_delete(name)
        return r.returncode == 0, msg
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _schtasks_delete(name: str) -> tuple[bool, str]:
    r = subprocess.run(["schtasks", "/Delete", "/TN", name, "/F"],
                       capture_output=True, timeout=30, creationflags=NO_WINDOW)
    return r.returncode == 0, (r.stdout or r.stderr).decode("mbcs", "replace").strip()


def task_delete() -> tuple[bool, str]:
    """刪除開機工作（新名稱與改名前的舊名稱都刪；只在確定有工作存在時呼叫）。"""
    results = [_schtasks_delete(n) for n in (TASK_NAME, *LEGACY_NAMES)]
    done = [msg for ok, msg in results if ok]
    return (True, done[0]) if done else (False, results[0][1])


def migrate_legacy(command: str, execute: str, arguments: str, workdir: str, admin: bool) -> list[str]:
    """把改名前（LEGACY_NAMES）建立的開機啟動搬到新名稱，命令改成目前的程式位置。

    登錄項不需要系統管理員權限；工作排程需要系統管理員權限，沒有權限時保留舊工作（仍可正常啟動），下次以系統管理員執行時再搬。
    回傳搬移了哪些項目（記錄用）。
    """
    done = []
    if any(_read_value(n) is not None for n in LEGACY_NAMES):
        if _read_value(VALUE_NAME) is None:
            enable(command)                    # 以新名稱寫入，並刪除舊名稱
        else:
            for name in LEGACY_NAMES:
                _delete_value(name)
        done.append("登錄項")
    if admin:
        t = task_read()
        if t and t.get("name") in LEGACY_NAMES:
            ok, msg = task_create(execute, arguments, workdir)   # 建立新名稱的工作後會刪除舊的
            done.append("工作排程" if ok else f"工作排程（失敗：{msg}）")
    return done
