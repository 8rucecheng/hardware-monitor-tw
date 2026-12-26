"""HP 商用電腦的韌體感測器（root\\WMI 的 HPBIOS_BIOSNumericSensor）：溫度與風扇轉速，不需另外安裝驅動。

- 只有 HP 商用機種（EliteBook、ProBook、ZBook、Elite／Pro 桌機等）的 BIOS 提供；其他品牌或機種會顯示「沒有 HP 韌體感測器」。
- Windows 預設只允許系統管理員讀取這類韌體 WMI 介面；沒有管理員權限時會顯示原因，不影響其他功能。
- 數值格式依 Linux hp-wmi-sensors 文件：數值＝CurrentReading × 10^UnitModifier；
  BaseUnits 2＝°C、3＝°F、4＝K、19＝RPM；OperationalStatus 12（No Contact）表示沒有接上，略過。
- 讀取用一個常駐的 PowerShell 每 3 秒查詢一次（只在偵測到 HP 感測器時才啟動），避免每次取樣都開新程序。
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import threading

from ..core import Hardware, Provider, Sensor

log = logging.getLogger("monitor")

NO_WINDOW = 0x08000000
_QUERY = ("@(Get-CimInstance -Namespace root/WMI -ClassName HPBIOS_BIOSNumericSensor -ErrorAction Stop | "
          "Select-Object Name,SensorType,OtherSensorType,BaseUnits,UnitModifier,CurrentReading,OperationalStatus)")
_PROBE = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
          f"try {{ $x = {_QUERY}; ConvertTo-Json -InputObject $x -Compress -Depth 3 }} "
          "catch { 'ERR ' + $_.Exception.NativeErrorCode + ' ' + $_.Exception.Message }")
_LOOP = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
         f"while ($true) {{ try {{ $x = {_QUERY}; ConvertTo-Json -InputObject $x -Compress -Depth 3 }} "
         "catch { 'ERR ' + $_.Exception.NativeErrorCode }; [Console]::Out.Flush(); Start-Sleep -Seconds 3 }")


def _scalar(v):
    """OperationalStatus 在部分機種是陣列，取第一個值。"""
    if isinstance(v, list):
        return v[0] if v else None
    return v


def convert(item: dict) -> tuple[str, str, float] | None:
    """把一筆 HPBIOS_BIOSNumericSensor 轉成 (kind, unit, 數值)；不是溫度或風扇、或沒有接上時回傳 None。"""
    if _scalar(item.get("OperationalStatus")) == 12:          # No Contact
        return None
    try:
        raw = float(item.get("CurrentReading"))
        mod = int(item.get("UnitModifier") or 0)
        units = int(item.get("BaseUnits") or 0)
    except (TypeError, ValueError):
        return None
    v = raw * (10 ** mod)
    if units == 2:
        return "temperature", "°C", v
    if units == 3:
        return "temperature", "°C", (v - 32) * 5 / 9
    if units == 4:
        return "temperature", "°C", v - 273.15
    if units == 19:
        return "fan", "RPM", v
    return None


def _ps(script: str, timeout: float = 60):
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, timeout=timeout, creationflags=NO_WINDOW)


class HPWmiProvider(Provider):
    key = "hpwmi"
    title = "HP 韌體感測器"
    description = ("HP 商用電腦 BIOS 透過 WMI 回報的溫度與風扇轉速（不需另外安裝驅動，但 Windows 只允許系統管理員讀取）。"
                   "其他品牌的筆電沒有公開的介面。")

    def start(self) -> None:
        self.vals: dict[str, float] = {}
        self.ids: dict[str, str] = {}          # 感測器名稱 → 感測器 id
        self.proc = None
        self.status = "偵測中…"
        # PowerShell 啟動要 1～3 秒，放到背景偵測，不拖慢程式啟動；找到感測器後才把 ok 設為 True 開始取樣
        threading.Thread(target=self._probe, daemon=True, name="hpwmi-probe").start()

    def _probe(self) -> None:
        try:
            r = _ps(_PROBE)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.status, self.detail = "無法查詢", f"{type(e).__name__}: {e}"
            return
        out = r.stdout.decode("utf-8", "ignore").strip()
        if out.startswith("ERR"):
            code = out.split()[1] if len(out.split()) > 1 else ""
            if code in ("InvalidClass", "InvalidNamespace", "NotFound", "NotSupported"):
                self.status = "沒有 HP 韌體感測器"
                self.detail = "這台電腦不是提供此介面的 HP 商用機種。"
            elif code == "AccessDenied":
                self.status = "需要系統管理員權限"
                self.detail = "這台 HP 電腦有韌體感測器，但 Windows 只允許系統管理員讀取。"
            else:
                self.status, self.detail = "無法讀取", out[4:200]
            return
        items = self._parse(out)
        if not self._register(items):
            self.status = "沒有可用的讀數"
            self.detail = "HP 韌體感測器沒有回報溫度或風扇轉速。"
            return
        self._update(items)
        try:
            self.proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", _LOOP],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            threading.Thread(target=self._reader, daemon=True, name="hpwmi").start()
        except OSError as e:
            log.warning("hpwmi loop start failed: %s", e)
        self.ok = True
        n_t = sum(1 for s in self.ids.values() if self.reg.sensors[s].kind == "temperature")
        self.status = f"運作中（溫度 {n_t}、風扇 {len(self.ids) - n_t}）"
        self.detail = "「Thermal Index」類讀數是 BIOS 的估計值，可能與實際溫度相差數度。"

    @staticmethod
    def _parse(text: str) -> list[dict]:
        try:
            data = json.loads(text)
        except ValueError:
            return []
        if isinstance(data, dict):
            data = [data]
        return [x for x in data if isinstance(x, dict)]

    def _register(self, items: list[dict]) -> bool:
        if "hpwmi" not in self.reg.hardware:
            self.reg.add_hardware(Hardware("hpwmi", "motherboard", "HP 韌體感測器（BIOS）", self.key, order=85, info={
                "說明": "HP 商用電腦 BIOS 透過 WMI（HPBIOS_BIOSNumericSensor）回報的讀數",
            }))
        seen: dict[str, int] = {}
        for it in items:
            c = convert(it)
            name = str(it.get("Name") or "").strip()
            if c is None or not name:
                continue
            seen[name] = seen.get(name, 0) + 1
            key = name if seen[name] == 1 else f"{name} #{seen[name]}"
            if key in self.ids:
                continue
            slug = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_") or str(len(self.ids))
            sid = f"hpwmi/{slug}"
            self.ids[key] = sid
            self.reg.add_sensor(Sensor(sid, "hpwmi", key, c[0], c[1], self.key, None, 0 if c[0] == "fan" else 1))
        return bool(self.ids)

    def _update(self, items: list[dict]) -> None:
        seen: dict[str, int] = {}
        vals: dict[str, float] = {}
        for it in items:
            name = str(it.get("Name") or "").strip()
            seen[name] = seen.get(name, 0) + 1
            key = name if seen[name] == 1 else f"{name} #{seen[name]}"
            sid = self.ids.get(key)
            c = convert(it)
            if sid and c is not None:
                vals[sid] = c[2]
        self.vals = vals

    def _reader(self) -> None:
        for line in self.proc.stdout:
            text = line.decode("utf-8", "ignore").strip()
            if not text or text.startswith("ERR"):
                continue
            self._update(self._parse(text))

    def poll(self, out: dict[str, float]) -> None:
        out.update(self.vals)

    def stop(self) -> None:
        p = getattr(self, "proc", None)
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass
