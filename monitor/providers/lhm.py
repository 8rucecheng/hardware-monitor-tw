"""LibreHardwareMonitor（選用）：透過 pythonnet 在程式內載入 LibreHardwareMonitorLib。

- 需以系統管理員身分執行
- CPU 溫度／主機板風扇需要先安裝 PawnIO 驅動（https://pawnio.eu/）
- 預設關閉，可在「資料來源」頁面啟用
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from ..core import Hardware, Provider, Sensor, is_temp_margin
from ..winapi import is_admin

log = logging.getLogger("monitor")

KIND = {
    "Voltage": ("voltage", "V", 3), "Current": ("current", "A", 2), "Power": ("power", "W", 1),
    "Clock": ("clock", "MHz", 0), "Temperature": ("temperature", "°C", 1), "Load": ("usage", "%", 1),
    "Frequency": ("clock", "Hz", 0), "Fan": ("fan", "RPM", 0), "Flow": ("other", "L/h", 1),
    "Control": ("level", "%", 0), "Level": ("level", "%", 0), "Factor": ("other", "", 2),
    "Data": ("data", "GB", 2), "SmallData": ("data", "MB", 1), "Throughput": ("throughput", "B/s", 0),
    "TimeSpan": ("time", "s", 0), "Energy": ("other", "mWh", 0), "Noise": ("other", "dBA", 0),
    "Humidity": ("level", "%", 0), "Conductivity": ("other", "µS/cm", 1),
}
HW_TYPE = {
    "Cpu": "cpu", "GpuNvidia": "gpu", "GpuAmd": "gpu", "GpuIntel": "gpu", "Memory": "memory",
    "Motherboard": "motherboard", "SuperIO": "motherboard", "EmbeddedController": "motherboard",
    "Storage": "disk", "Network": "network", "Cooler": "fan", "Psu": "other", "Battery": "other",
}


class LHMProvider(Provider):
    key = "lhm"
    title = "LibreHardwareMonitor（選用）"
    description = ("在本程式內載入 LibreHardwareMonitorLib 讀取 CPU 溫度、功耗、主機板風扇與電壓。"
                   "需系統管理員權限，CPU／主機板感測需另外安裝 PawnIO 驅動。")

    def __init__(self, reg, settings, lib_dir: Path) -> None:
        super().__init__(reg, settings)
        self.lib_dir = lib_dir

    def start(self) -> None:
        if not self.settings.get("lhm_enabled"):
            self.status = "未啟用"
            self.detail = "可在本頁下方「設定」勾選啟用。"
            return
        if not is_admin():
            self.status = "需要系統管理員權限"
            self.detail = "請按右上角「以系統管理員重新啟動」。"
            return
        dll = self.lib_dir / "LibreHardwareMonitorLib.dll"
        if not dll.exists():
            self.status = "找不到 LibreHardwareMonitorLib.dll"
            self.detail = "請執行 setup.bat（或 tools\\fetch_lhm.py）下載。"
            return
        try:
            from pythonnet import load
            try:
                load("netfx")
            except RuntimeError:
                pass  # 已載入
            import clr  # noqa: F401
            import System
            from System import AppDomain
            from System.Reflection import Assembly, AssemblyName

            lib = str(self.lib_dir)

            def resolve(sender, args):  # 忽略版本差異，直接從 lib/lhm 載入
                name = AssemblyName(args.Name).Name
                p = os.path.join(lib, name + ".dll")
                return Assembly.LoadFrom(p) if os.path.exists(p) else None

            AppDomain.CurrentDomain.AssemblyResolve += System.ResolveEventHandler(resolve)
            clr.AddReference(str(dll))
            from LibreHardwareMonitor.Hardware import Computer  # type: ignore

            c = Computer()
            c.IsCpuEnabled = True
            c.IsGpuEnabled = True
            c.IsMemoryEnabled = True
            c.IsMotherboardEnabled = True
            c.IsControllerEnabled = True
            c.IsStorageEnabled = bool(self.settings.get("lhm_storage", False))
            c.IsNetworkEnabled = False
            c.IsPsuEnabled = True
            c.Open()
            self.c = c
        except Exception as e:  # noqa: BLE001
            log.exception("LHM load failed")
            self.status = "載入失敗"
            self.detail = f"{type(e).__name__}: {e}"
            return
        self.map: dict[str, object] = {}
        self._discover()
        self.ok = True
        n_temp = sum(1 for s in self.reg.sensors.values() if s.source == self.key and s.kind == "temperature")
        n_fan = sum(1 for s in self.reg.sensors.values() if s.source == self.key and s.kind == "fan")
        self.status = f"運作中（{len(self.map)} 個感測器，溫度 {n_temp}、風扇 {n_fan}）"
        if n_temp == 0:
            self.detail = "沒有讀到溫度：通常是尚未安裝 PawnIO 驅動。"

    def _walk(self, hw, parent_name: str | None = None):
        hw.Update()
        yield hw, parent_name
        for sub in hw.SubHardware:
            yield from self._walk(sub, str(hw.Name))

    def _discover(self) -> None:
        for hw, parent in self._walk_all():
            ident = str(hw.Identifier)
            hid = "lhm:" + ident
            name = str(hw.Name) if not parent else f"{parent} / {hw.Name}"
            self.reg.add_hardware(Hardware(hid, HW_TYPE.get(str(hw.HardwareType), "other"), name, self.key, order=150))
            for s in hw.Sensors:
                st = str(s.SensorType)
                kind, unit, dec = KIND.get(st, ("other", "", 1))
                if kind == "temperature" and is_temp_margin(str(s.Name)):
                    kind = "other"   # 「距離 TjMax」是離降頻溫度還有幾度，不是實際溫度
                sid = "lhm" + str(s.Identifier)
                if sid not in self.map:
                    self.map[sid] = s
                    self.reg.add_sensor(Sensor(sid, hid, str(s.Name), kind, unit, self.key, None, dec))

    def _walk_all(self):
        for hw in self.c.Hardware:
            yield from self._walk(hw)

    def poll(self, out: dict[str, float]) -> None:
        for hw in self.c.Hardware:
            hw.Update()
            for sub in hw.SubHardware:
                sub.Update()
        for sid, s in self.map.items():
            v = s.Value
            if v is not None:
                out[sid] = float(v)

    def stop(self) -> None:
        try:
            self.c.Close()
        except Exception:  # noqa: BLE001
            pass
