"""NVIDIA 顯示卡：透過驅動內建的 NVML（nvml.dll）讀取，不需系統管理員權限。"""
from __future__ import annotations

import ctypes
import os

from ..core import Hardware, Provider, Sensor

NVML_PATHS = [
    os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"),
    r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll",
]


class _Util(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _Mem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _FanRpm(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint), ("fan", ctypes.c_uint), ("speed", ctypes.c_uint)]


class NvidiaProvider(Provider):
    key = "nvml"
    title = "NVIDIA NVML"
    description = "NVIDIA 顯示卡使用率、溫度、風扇、顯示記憶體、功耗、時脈。"

    def start(self) -> None:
        lib = None
        for p in NVML_PATHS:
            if os.path.exists(p):
                try:
                    lib = ctypes.CDLL(p)
                    break
                except OSError:
                    continue
        if lib is None:
            self.status = "未偵測到 NVIDIA 驅動"
            return
        self.lib = lib
        if lib.nvmlInit_v2() != 0:
            self.status = "NVML 初始化失敗"
            return
        n = ctypes.c_uint(0)
        lib.nvmlDeviceGetCount_v2(ctypes.byref(n))
        drv = ctypes.create_string_buffer(80)
        lib.nvmlSystemGetDriverVersion(drv, 80)
        self.devices = []
        for i in range(n.value):
            h = ctypes.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(h)) != 0:
                continue
            name = ctypes.create_string_buffer(96)
            lib.nvmlDeviceGetName(h, name, 96)
            nm = name.value.decode("utf-8", "replace")
            hid = f"gpu{i}"
            mem = _Mem()
            lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(mem))
            info = {"驅動程式版本": drv.value.decode(), "專用 GPU 記憶體": f"{mem.total / 1024 ** 3:.1f} GB"}
            pl = ctypes.c_uint(0)
            if lib.nvmlDeviceGetEnforcedPowerLimit(h, ctypes.byref(pl)) == 0:
                info["功耗上限"] = f"{pl.value / 1000:.0f} W"
            link_gen, link_w = ctypes.c_uint(0), ctypes.c_uint(0)
            if lib.nvmlDeviceGetMaxPcieLinkGeneration(h, ctypes.byref(link_gen)) == 0 and \
                    lib.nvmlDeviceGetMaxPcieLinkWidth(h, ctypes.byref(link_w)) == 0:
                info["PCIe"] = f"Gen{link_gen.value} x{link_w.value}"
            self.reg.add_hardware(Hardware(hid, "gpu", nm, self.key, order=40 + i, info=info))
            nf = ctypes.c_uint(0)
            n_fans = nf.value if lib.nvmlDeviceGetNumFans(h, ctypes.byref(nf)) == 0 else 0
            has_rpm = hasattr(lib, "nvmlDeviceGetFanSpeedRPM")
            dev = {"h": h, "hid": hid, "i": i, "fans": n_fans, "rpm": has_rpm, "total": mem.total}
            self.devices.append(dev)
            p = f"nvml/gpu{i}"
            R = self.reg.add_sensor
            R(Sensor(f"{p}/util", hid, "GPU 使用率", "usage", "%", self.key, "usage", 0))
            R(Sensor(f"{p}/memutil", hid, "記憶體控制器使用率", "usage", "%", self.key, "memctl", 0))
            R(Sensor(f"{p}/enc", hid, "影像編碼器使用率", "usage", "%", self.key, "enc", 0))
            R(Sensor(f"{p}/dec", hid, "影像解碼器使用率", "usage", "%", self.key, "dec", 0))
            R(Sensor(f"{p}/temp", hid, "GPU 溫度", "temperature", "°C", self.key, "temp", 0))
            R(Sensor(f"{p}/vram_used", hid, "已用顯示記憶體", "memory", "B", self.key, "vram_used", 0))
            R(Sensor(f"{p}/vram_total", hid, "顯示記憶體總量", "memory", "B", self.key, "vram_total", 0))
            R(Sensor(f"{p}/vram_pct", hid, "顯示記憶體使用率", "usage", "%", self.key, "vram_pct", 1))
            R(Sensor(f"{p}/power", hid, "GPU 功耗", "power", "W", self.key, "power", 1))
            R(Sensor(f"{p}/clk_gfx", hid, "核心時脈", "clock", "MHz", self.key, "clock", 0))
            R(Sensor(f"{p}/clk_mem", hid, "記憶體時脈", "clock", "MHz", self.key, "clock_mem", 0))
            R(Sensor(f"{p}/pstate", hid, "效能狀態 (P-State)", "other", "", self.key, "pstate", 0))
            for f in range(n_fans):
                R(Sensor(f"{p}/fan{f}", hid, f"風扇 {f + 1} 轉速比例", "level", "%", self.key, "fan" if f == 0 else f"fan{f}", 0))
                if has_rpm:
                    R(Sensor(f"{p}/fanrpm{f}", hid, f"風扇 {f + 1}", "fan", "RPM", self.key, "fan_rpm" if f == 0 else f"fan_rpm{f}", 0))
        self.ok = bool(self.devices)
        self.status = f"運作中（{len(self.devices)} 張顯示卡）" if self.ok else "沒有可用的 NVIDIA 顯示卡"

    def poll(self, out: dict[str, float]) -> None:
        lib = self.lib
        u = ctypes.c_uint(0)
        per = ctypes.c_uint(0)
        for d in self.devices:
            h, p = d["h"], f"nvml/gpu{d['i']}"
            ut = _Util()
            if lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(ut)) == 0:
                out[f"{p}/util"] = ut.gpu
                out[f"{p}/memutil"] = ut.memory
            if lib.nvmlDeviceGetEncoderUtilization(h, ctypes.byref(u), ctypes.byref(per)) == 0:
                out[f"{p}/enc"] = u.value
            if lib.nvmlDeviceGetDecoderUtilization(h, ctypes.byref(u), ctypes.byref(per)) == 0:
                out[f"{p}/dec"] = u.value
            if lib.nvmlDeviceGetTemperature(h, 0, ctypes.byref(u)) == 0:
                out[f"{p}/temp"] = u.value
            m = _Mem()
            if lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(m)) == 0:
                out[f"{p}/vram_used"] = m.used
                out[f"{p}/vram_total"] = m.total
                out[f"{p}/vram_pct"] = m.used / m.total * 100 if m.total else 0
            if lib.nvmlDeviceGetPowerUsage(h, ctypes.byref(u)) == 0:
                out[f"{p}/power"] = u.value / 1000.0
            if lib.nvmlDeviceGetClockInfo(h, 0, ctypes.byref(u)) == 0:
                out[f"{p}/clk_gfx"] = u.value
            if lib.nvmlDeviceGetClockInfo(h, 2, ctypes.byref(u)) == 0:
                out[f"{p}/clk_mem"] = u.value
            ps = ctypes.c_int(0)
            if lib.nvmlDeviceGetPerformanceState(h, ctypes.byref(ps)) == 0:
                out[f"{p}/pstate"] = ps.value
            for f in range(d["fans"]):
                if lib.nvmlDeviceGetFanSpeed_v2(h, f, ctypes.byref(u)) == 0:
                    out[f"{p}/fan{f}"] = u.value
                if d["rpm"]:
                    fr = _FanRpm()
                    fr.version = ctypes.sizeof(_FanRpm) | (1 << 24)
                    fr.fan = f
                    if lib.nvmlDeviceGetFanSpeedRPM(h, ctypes.byref(fr)) == 0:
                        out[f"{p}/fanrpm{f}"] = fr.speed

    def stop(self) -> None:
        try:
            self.lib.nvmlShutdown()
        except Exception:  # noqa: BLE001
            pass
