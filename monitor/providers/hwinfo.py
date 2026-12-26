"""HWiNFO 共享記憶體讀取（需在 HWiNFO 設定中勾選「Shared Memory Support」）。

HWiNFO 以自己的驅動讀取 CPU 溫度、主機板溫度、風扇轉速、電壓等，
本工具只讀取它公開的共享記憶體，不需系統管理員權限。
"""
from __future__ import annotations

import ctypes
import struct

from ..core import Hardware, Provider, Sensor, is_temp_margin
from ..winapi import kernel32

MAP_NAME = "Global\\HWiNFO_SENS_SM2"
FILE_MAP_READ = 0x0004
KINDS = {1: "temperature", 2: "voltage", 3: "fan", 4: "current", 5: "power", 6: "clock", 7: "usage", 8: "other"}
HDR = struct.Struct("<IIIqIIIIII")


def _guess_type(name: str) -> str:
    """依 HWiNFO 感測器群組名稱判斷硬體類型（順序很重要：例如「S.M.A.R.T.: INTEL SSD…」是磁碟不是 CPU）。"""
    n = name.lower()
    if n.startswith(("s.m.a.r.t", "drive:", "磁碟")) or "nvme" in n:
        return "disk"
    if n.startswith(("network", "網路")) or any(k in n for k in ("ethernet", "wi-fi", "wireless", "wlan")):
        return "network"
    if n.startswith(("gpu", "dgpu", "igpu")) or "nvidia" in n or "radeon" in n:
        return "gpu"
    if n.startswith("cpu"):
        return "cpu"
    if n.startswith("system:") or any(k in n for k in (
            "nuvoton", "ite it", "fintek", "winbond", "pch", "embedded controller", "chipset", "super i/o")):
        return "motherboard"
    if n.startswith(("memory", "dimm", "spd")):
        return "memory"
    return "other"


def _dec(raw: bytes, utf8: bool) -> str:
    raw = raw.split(b"\0", 1)[0]
    if utf8:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    return raw.decode("mbcs", "replace")


class HWiNFOProvider(Provider):
    key = "hwinfo"
    title = "HWiNFO 共享記憶體"
    description = "讀取正在執行的 HWiNFO 所公開的全部感測器（CPU 溫度、風扇、電壓…）。需在 HWiNFO 設定勾選「Shared Memory Support」。"

    def start(self) -> None:
        self.ok = True          # 持續嘗試連線；HWiNFO 可能稍後才開啟共享記憶體
        self.connected = False
        self.known: set[str] = set()
        self.status = "等待 HWiNFO"
        self.detail = "請開啟 HWiNFO（感測器視窗），並在「設定 → 一般/使用者介面」勾選 Shared Memory Support。"
        self.tries = 0

    def _read_all(self) -> bytes | None:
        h = kernel32.OpenFileMappingW(FILE_MAP_READ, False, MAP_NAME)
        if not h:
            return None
        try:
            p = kernel32.MapViewOfFile(h, FILE_MAP_READ, 0, 0, 0)
            if not p:
                return None
            try:
                hdr = ctypes.string_at(p, HDR.size)
                sig, ver, rev, poll_t, so, ss, sn, ro, rs, rn = HDR.unpack(hdr)
                if sig != 0x53695748:   # 'HWiS'
                    return b"DEAD"
                total = max(so + ss * sn, ro + rs * rn)
                return ctypes.string_at(p, total)
            finally:
                kernel32.UnmapViewOfFile(p)
        finally:
            kernel32.CloseHandle(h)

    def poll(self, out: dict[str, float]) -> None:
        self.tries += 1
        if not self.connected and self.tries % 5 != 1:
            return
        data = self._read_all()
        if data is None or data == b"DEAD":
            if self.connected:
                self.status = "HWiNFO 已關閉或停止共享"
            self.connected = False
            return
        sig, ver, rev, poll_t, so, ss, sn, ro, rs, rn = HDR.unpack_from(data, 0)
        if not self.connected:
            self.connected = True
        self.status = f"已連線（{sn} 個感測器群組，{rn} 個讀數）"
        self.detail = f"HWiNFO 共享記憶體 v{ver}.{rev}"

        # 以 HWiNFO 的感測器 ID + 執行個體編號當作穩定識別碼（不受清單順序影響）
        groups: list[str] = []
        for i in range(sn):
            o = so + i * ss
            sid, inst = struct.unpack_from("<II", data, o)
            name = _dec(data[o + 8 + 128:o + 8 + 256], False) or _dec(data[o + 8:o + 136], False)
            if ss >= 264 + 128:
                u = _dec(data[o + 264:o + 392], True)
                if u:
                    name = u
            hid = f"hwinfo:{sid:08X}_{inst}"
            groups.append(hid)
            if hid not in self.reg.hardware:
                self.reg.add_hardware(Hardware(hid, _guess_type(name), name, self.key, order=200 + i))

        for i in range(rn):
            o = ro + i * rs
            t, sidx, rid = struct.unpack_from("<III", data, o)
            label = _dec(data[o + 140:o + 268], False) or _dec(data[o + 12:o + 140], False)
            unit = _dec(data[o + 268:o + 284], False)
            if rs >= 316 + 144:
                ul = _dec(data[o + 316:o + 444], True)
                uu = _dec(data[o + 444:o + 460], True)
                label = ul or label
                unit = uu or unit
            value = struct.unpack_from("<d", data, o + 284)[0]
            if sidx >= len(groups):
                continue
            hid = groups[sidx]
            key = f"hwinfo/{hid[7:]}/{t}_{rid}"
            if key not in self.known:
                self.known.add(key)
                kind = KINDS.get(t, "other")
                if kind == "temperature" and is_temp_margin(label):
                    kind = "other"   # 「距離 TjMax」是離降頻溫度還有幾度，不是實際溫度
                unit = unit.replace("\xb0", "°").strip()
                if kind == "temperature" and unit in ("°C", "C", "℃", ""):
                    unit = "°C"
                dec = 0 if kind in ("fan", "clock") else (3 if kind == "voltage" else 1)
                self.reg.add_sensor(Sensor(key, hid, label, kind, unit, self.key, None, dec))
            out[key] = value
