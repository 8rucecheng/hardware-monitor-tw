"""筆電電池（不需另外安裝驅動）：電量、充放電功率、電壓、健康度（完全充電容量／設計容量）、循環次數。

透過 Windows 內建電池類別驅動的 IOCTL 讀取（與 powercfg /batteryreport 同一個來源）。
桌上型電腦沒有電池時，這個資料來源不會登錄任何硬體。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import struct
import uuid

from ..core import Hardware, Provider, Sensor
from ..winapi import close_handle, ioctl, open_device

log = logging.getLogger("monitor")

_setupapi = ctypes.WinDLL("setupapi", use_last_error=True)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


def _guid(s: str) -> _GUID:
    u = uuid.UUID(s)
    g = _GUID(u.time_low, u.time_mid, u.time_hi_version)
    g.Data4[:] = list(u.bytes[8:])
    return g


class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", _GUID), ("Flags", wt.DWORD), ("Reserved", ctypes.c_size_t)]


GUID_DEVCLASS_BATTERY = _guid("72631e54-78a4-11d0-bcf7-00aa00b7b32a")
_setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
_setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(_GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
_setupapi.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_GUID), wt.DWORD,
                                                  ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA)]
_setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
                                                       ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
_setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

# CTL_CODE(FILE_DEVICE_BATTERY = 0x29, function, METHOD_BUFFERED, FILE_READ_ACCESS)
IOCTL_BATTERY_QUERY_TAG = 0x294040
IOCTL_BATTERY_QUERY_INFORMATION = 0x294044
IOCTL_BATTERY_QUERY_STATUS = 0x29404C
# BATTERY_QUERY_INFORMATION_LEVEL
LV_INFORMATION, LV_TEMPERATURE, LV_DEVICE_NAME, LV_MANUFACTURE_DATE, LV_MANUFACTURE_NAME = 0, 2, 4, 5, 6
CAP_RELATIVE = 0x40000000            # BATTERY_CAPACITY_RELATIVE：容量是相對值，不是 mWh
UNKNOWN_U32 = 0xFFFFFFFF             # BATTERY_UNKNOWN_CAPACITY／VOLTAGE
UNKNOWN_RATE = -0x80000000           # BATTERY_UNKNOWN_RATE（0x80000000 當成有號數）
ON_LINE, DISCHARGING, CHARGING, CRITICAL = 1, 2, 4, 8
CHEMISTRY = {"PbAc": "鉛酸", "LION": "鋰離子", "Li-I": "鋰離子", "NiCd": "鎳鎘", "NiMH": "鎳氫", "NiZn": "鎳鋅", "RAM": "鹼性"}


def _battery_paths() -> list[str]:
    """列出所有電池裝置的路徑（SetupDi 列舉 GUID_DEVCLASS_BATTERY 介面）。"""
    hdev = _setupapi.SetupDiGetClassDevsW(ctypes.byref(GUID_DEVCLASS_BATTERY), None, None, 0x02 | 0x10)  # PRESENT | DEVICEINTERFACE
    if not hdev or hdev == ctypes.c_void_p(-1).value:
        return []
    paths = []
    try:
        for i in range(8):
            did = _SP_DEVICE_INTERFACE_DATA()
            did.cbSize = ctypes.sizeof(did)
            if not _setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(GUID_DEVCLASS_BATTERY), i, ctypes.byref(did)):
                break
            need = wt.DWORD()
            _setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(did), None, 0, ctypes.byref(need), None)
            if need.value < 8:
                continue
            buf = ctypes.create_string_buffer(need.value)
            ctypes.c_uint32.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6   # cbSize
            if _setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(did), buf, need, None, None):
                paths.append(ctypes.wstring_at(ctypes.addressof(buf) + 4))
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return paths


class _Battery:
    def __init__(self, path: str) -> None:
        self.path = path
        # 電池 IOCTL 只需要讀取權限：先以 GENERIC_READ 開啟，不行再試讀寫
        self.h = open_device(path, 0x80000000) or open_device(path, 0x80000000 | 0x40000000)
        self.tag = 0

    def close(self) -> None:
        close_handle(self.h)
        self.h = None

    def query_tag(self) -> int:
        r = ioctl(self.h, IOCTL_BATTERY_QUERY_TAG, struct.pack("<I", 0), 4) if self.h else None
        self.tag = struct.unpack("<I", r[:4])[0] if r and len(r) >= 4 else 0
        return self.tag

    def info(self, level: int, size: int) -> bytes | None:
        if not self.h or not self.tag:
            return None
        return ioctl(self.h, IOCTL_BATTERY_QUERY_INFORMATION, struct.pack("<Iil", self.tag, level, 0), size)

    def text(self, level: int) -> str:
        r = self.info(level, 512)
        return r.decode("utf-16-le", "ignore").split("\x00", 1)[0].strip() if r else ""

    def status(self) -> tuple[int, int, int, int] | None:
        if not self.h or not self.tag:
            return None
        r = ioctl(self.h, IOCTL_BATTERY_QUERY_STATUS, struct.pack("<IIIII", self.tag, 0, 0, 0, 0), 16)
        return struct.unpack("<IIIi", r[:16]) if r and len(r) >= 16 else None


class BatteryProvider(Provider):
    key = "battery"
    title = "電池"
    description = "筆電電池的電量、充放電功率、電壓、健康度與循環次數（Windows 內建，不需另外安裝驅動）。"

    def start(self) -> None:
        self.bats: list[_Battery] = []
        self.static: list[dict] = []
        self.tick = 0
        for p in _battery_paths():
            b = _Battery(p)
            if b.h and b.query_tag():
                self.bats.append(b)
            else:
                b.close()
        if not self.bats:
            self.status = "沒有電池"
            self.detail = "桌上型電腦沒有電池；筆電若未偵測到，請確認電池已裝上。"
            return
        for i, b in enumerate(self.bats):
            hid = f"bat{i}"
            st = self._read_static(b)
            self.static.append(st)
            name = st.pop("_name") or f"電池 {i + 1}"
            self.reg.add_hardware(Hardware(hid, "battery", name, self.key, order=45 + i, info=st))
            for sid, nm, kind, unit, role, dec in [
                (f"bat/{i}/charge", "電量", "level", "%", "charge", 0),
                (f"bat/{i}/discharge", "放電功率", "power", "W", "discharge", 1),
                (f"bat/{i}/chargerate", "充電功率", "power", "W", "chargerate", 1),
                (f"bat/{i}/voltage", "電壓", "voltage", "V", "voltage", 2),
                (f"bat/{i}/remaining", "剩餘容量", "other", "Wh", "remaining", 1),
                (f"bat/{i}/health", "健康度", "level", "%", "health", 0),
                (f"bat/{i}/state", "狀態", "other", "", "state", 0),
            ]:
                self.reg.add_sensor(Sensor(sid, hid, nm, kind, unit, self.key, role, dec))
            if self._temperature(b) is not None:
                self.reg.add_sensor(Sensor(f"bat/{i}/temp", hid, "電池溫度", "temperature", "°C", self.key, "temp", 1))
        self.tick = 0
        self.ok = True
        self.status = f"運作中（{len(self.bats)} 顆電池）"

    def _read_static(self, b: _Battery) -> dict:
        r = b.info(LV_INFORMATION, 36)
        out: dict = {"_name": b.text(LV_DEVICE_NAME)}
        b.caps = b.design = b.full = b.cycles = 0
        if r and len(r) >= 32:
            caps, _tech, _res, chem, design, full, _a1, _a2, _bias = struct.unpack("<IB3s4sIIIII", r[:32])
            cycles = struct.unpack("<I", r[32:36])[0] if len(r) >= 36 else 0
            b.caps, b.design, b.full, b.cycles = caps, design, full, cycles
            chem_s = chem.decode("ascii", "ignore").strip("\x00 ")
            if chem_s:
                out["化學類型"] = CHEMISTRY.get(chem_s, chem_s)
            if not caps & CAP_RELATIVE:
                if design and design != UNKNOWN_U32:
                    out["設計容量"] = f"{design / 1000:.1f} Wh"
                if full and full != UNKNOWN_U32:
                    out["完全充電容量"] = f"{full / 1000:.1f} Wh"
            if design and full and design != UNKNOWN_U32 and full != UNKNOWN_U32:
                out["健康度"] = f"{min(100.0, full / design * 100):.0f}%（完全充電容量 ÷ 設計容量）"
            if cycles:
                out["循環次數"] = str(cycles)
        maker = b.text(LV_MANUFACTURE_NAME)
        if maker:
            out["製造商"] = maker
        d = b.info(LV_MANUFACTURE_DATE, 4)
        if d and len(d) >= 4:
            day, month, year = struct.unpack("<BBH", d[:4])
            if 1 <= month <= 12 and 1 <= day <= 31 and 1990 <= year <= 2100:
                out["製造日期"] = f"{year}-{month:02d}-{day:02d}"
        return out

    @staticmethod
    def _temperature(b: _Battery) -> float | None:
        r = b.info(LV_TEMPERATURE, 4)
        if not r or len(r) < 4:
            return None
        k10 = struct.unpack("<I", r[:4])[0]
        c = k10 / 10 - 273.15
        return c if -20 <= c <= 100 else None

    def poll(self, out: dict[str, float]) -> None:
        self.tick += 1
        for i, b in enumerate(self.bats):
            if self.tick % 60 == 0:      # 每分鐘重新讀一次靜態資訊（完全充電容量、循環次數會慢慢變）
                if not b.query_tag():
                    continue
                st = self._read_static(b)
                st.pop("_name", None)
                self.reg.update_info(f"bat{i}", st)
            s = b.status()
            if s is None:
                b.query_tag()            # 電池被拔掉又裝回時 tag 會變，重新取得
                continue
            state, cap, volt, rate = s
            out[f"bat/{i}/state"] = float(state)
            rel = bool(b.caps & CAP_RELATIVE)
            if cap != UNKNOWN_U32 and b.full and b.full != UNKNOWN_U32:
                out[f"bat/{i}/charge"] = min(100.0, cap / b.full * 100)
                if not rel:
                    out[f"bat/{i}/remaining"] = cap / 1000
            if volt != UNKNOWN_U32 and volt:
                out[f"bat/{i}/voltage"] = volt / 1000
            if rate != UNKNOWN_RATE and not rel:
                # Rate：mW，正值＝充電、負值＝放電；拆成兩個正值方便畫圖
                out[f"bat/{i}/discharge"] = max(0.0, -rate / 1000)
                out[f"bat/{i}/chargerate"] = max(0.0, rate / 1000)
            if b.design and b.full and b.design != UNKNOWN_U32 and b.full != UNKNOWN_U32:
                out[f"bat/{i}/health"] = min(100.0, b.full / b.design * 100)
            if f"bat/{i}/temp" in self.reg.sensors:
                t = self._temperature(b)
                if t is not None:
                    out[f"bat/{i}/temp"] = t

    def stop(self) -> None:
        for b in getattr(self, "bats", []):
            b.close()
