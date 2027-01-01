"""系統效能：CPU、記憶體、磁碟活動、網路、ACPI 熱區（皆不需系統管理員權限）。"""
from __future__ import annotations

import ctypes
import json
import logging
import re
import subprocess
import threading
import time
import winreg

import psutil

from ..core import Hardware, Provider, Sensor
from ..winapi import PdhQuery

log = logging.getLogger("monitor")

MEM_TYPES = {20: "DDR", 21: "DDR2", 24: "DDR3", 26: "DDR4", 30: "LPDDR4", 34: "DDR5", 35: "LPDDR5"}
FORM_FACTORS = {8: "DIMM", 12: "SODIMM", 13: "SRIMM", 0: "未知"}

_CIM_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$cpu = @(Get-CimInstance Win32_Processor)
$cache = Get-CimInstance Win32_CacheMemory | Select-Object Purpose,InstalledSize,Level
$mem = Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity,Speed,ConfiguredClockSpeed,FormFactor,SMBIOSMemoryType,Manufacturer,PartNumber,DeviceLocator
$arr = Get-CimInstance Win32_PhysicalMemoryArray | Select-Object MemoryDevices
$gpu = Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion,DriverDate,PNPDeviceID
$board = Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer,Product
$bios = Get-CimInstance Win32_BIOS | Select-Object SMBIOSBIOSVersion,ReleaseDate
$os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber
$pf = Get-CimInstance Win32_PageFileUsage | Select-Object Name,AllocatedBaseSize,CurrentUsage
$na = @NICS@
@{
  cpu = ($cpu | Select-Object -First 1 Name,NumberOfCores,NumberOfLogicalProcessors,L2CacheSize,L3CacheSize,MaxClockSpeed,SocketDesignation,VirtualizationFirmwareEnabled)
  sockets = $cpu.Count; cache = $cache; mem = $mem; slots = $arr; gpu = $gpu; board = $board; bios = $bios
  os = $os; pagefile = $pf; netadapters = $na
} | ConvertTo-Json -Depth 4 -Compress
"""


# 已連線的網路介面卡（型號、連線類型）：啟動時與其他靜態資訊一起查詢，之後接上新的介面卡時單獨查詢
_NICS = 'Get-CimInstance Win32_NetworkAdapter -Filter "NetConnectionStatus=2" | Select-Object NetConnectionID,Name,AdapterType,Speed'
_CIM_SCRIPT = _CIM_SCRIPT.replace("@NICS@", _NICS)
_NIC_SCRIPT = ("$ErrorActionPreference='SilentlyContinue'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
               f"@{{ netadapters = @({_NICS}) }} | ConvertTo-Json -Depth 4 -Compress")


def run_cim(script: str = _CIM_SCRIPT) -> dict:
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, timeout=60, creationflags=0x08000000,
        )
        return json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except Exception as e:  # noqa: BLE001
        log.warning("CIM query failed: %s", e)
        return {}


def _as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return str(n)


DISK_GONE_TICKS = 2     # 連續幾次取樣都沒有這顆磁碟才算拔除（避免計數器偶爾少一筆就誤判）
NIC_GONE_TICKS = 3      # 網路介面卡同上；驅動程式重新載入時會短暫消失，多等一次


def _parse_disk(inst: str) -> tuple[int, str] | None:
    """PhysicalDisk 執行個體名稱（例如 "3 F: G:"）→ (磁碟編號, 磁碟機代號)；_Total 等回傳 None。"""
    m = re.match(r"^(\d+)\s*(.*)$", inst)
    return (int(m.group(1)), m.group(2).strip()) if m else None


def _volume_usage(letters: str) -> tuple[int, int]:
    """加總多個磁碟機代號（例如 "D: E:"）的已用與總容量；讀不到的磁碟區略過。"""
    used = total = 0
    for L in letters.split():
        try:
            u = psutil.disk_usage(L + "\\")
            used += u.used
            total += u.total
        except Exception:  # noqa: BLE001
            pass
    return used, total


class SystemProvider(Provider):
    key = "system"
    title = "Windows 效能計數器 + psutil"
    description = "CPU／記憶體／磁碟活動／網路流量，與工作管理員相同的資料來源。"

    def start(self) -> None:
        reg = self.reg
        q = PdhQuery()
        self.q = q
        q.add("cpu_util", r"\Processor Information(_Total)\% Processor Utility")
        q.add("cpu_util_lp", r"\Processor Information(*)\% Processor Utility", wildcard=True)
        q.add("cpu_perf", r"\Processor Information(_Total)\% Processor Performance", nocap=True)
        q.add("cpu_freq", r"\Processor Information(_Total)\Processor Frequency")
        # CPU 目前被限制到最高效能的百分之幾（100＝沒有限制；過熱、省電或電源計畫限制時會降低），不需驅動
        self.has_limit = q.add("cpu_limit", r"\Processor Information(_Total)\% Performance Limit")
        q.add("processes", r"\System\Processes")
        q.add("threads", r"\System\Threads")
        q.add("handles", r"\Process(_Total)\Handle Count")
        q.add("commit", r"\Memory\Committed Bytes")
        q.add("commit_limit", r"\Memory\Commit Limit")
        q.add("standby_core", r"\Memory\Standby Cache Core Bytes")
        q.add("standby_normal", r"\Memory\Standby Cache Normal Priority Bytes")
        q.add("standby_reserve", r"\Memory\Standby Cache Reserve Bytes")
        q.add("modified", r"\Memory\Modified Page List Bytes")
        q.add("pool_paged", r"\Memory\Pool Paged Bytes")
        q.add("pool_nonpaged", r"\Memory\Pool Nonpaged Bytes")
        q.add("disk_idle", r"\PhysicalDisk(*)\% Idle Time", wildcard=True)
        q.add("disk_read", r"\PhysicalDisk(*)\Disk Read Bytes/sec", wildcard=True)
        q.add("disk_write", r"\PhysicalDisk(*)\Disk Write Bytes/sec", wildcard=True)
        q.add("disk_resp", r"\PhysicalDisk(*)\Avg. Disk sec/Transfer", wildcard=True)
        q.add("disk_qlen", r"\PhysicalDisk(*)\Current Disk Queue Length", wildcard=True)
        self.has_tz = q.add("tz", r"\Thermal Zone Information(*)\High Precision Temperature", wildcard=True)
        # ACPI 熱區的被動散熱上限（100＝沒有降頻；韌體因溫度要求降頻時會低於 100）
        self.has_tz_passive = q.add("tz_passive", r"\Thermal Zone Information(*)\% Passive Limit", wildcard=True)
        q.collect()

        # ---- CPU
        name = self._cpu_name()
        self.n_logical = psutil.cpu_count(logical=True) or 1
        n_cores = psutil.cpu_count(logical=False) or self.n_logical
        base = self._cpu_base_mhz()
        reg.add_hardware(Hardware("cpu0", "cpu", name, self.key, order=10, info={
            "基本速度": f"{base / 1000:.2f} GHz" if base else "—",
            "核心": str(n_cores),
            "邏輯處理器": str(self.n_logical),
        }))
        reg.add_sensor(Sensor("sys/cpu/usage", "cpu0", "CPU 總使用率", "usage", "%", self.key, "usage"))
        reg.add_sensor(Sensor("sys/cpu/clock", "cpu0", "CPU 目前速度", "clock", "MHz", self.key, "clock", 0))
        if self.has_limit:
            reg.add_sensor(Sensor("sys/cpu/perf_limit", "cpu0", "CPU 效能上限", "level", "%", self.key, "perf_limit", 0))
        for i in range(self.n_logical):
            reg.add_sensor(Sensor(f"sys/cpu/lp{i}", "cpu0", f"邏輯處理器 #{i} 使用率", "usage", "%", self.key, f"lp{i}"))
        reg.add_sensor(Sensor("sys/cpu/processes", "cpu0", "處理程序", "count", "", self.key, "processes", 0))
        reg.add_sensor(Sensor("sys/cpu/threads", "cpu0", "執行緒", "count", "", self.key, "threads", 0))
        reg.add_sensor(Sensor("sys/cpu/handles", "cpu0", "控制代碼", "count", "", self.key, "handles", 0))
        reg.add_sensor(Sensor("sys/cpu/uptime", "cpu0", "運作時間", "time", "s", self.key, "uptime", 0))

        # ---- 記憶體
        vm = psutil.virtual_memory()
        installed = self._installed_mem()
        info = {"總記憶體": _fmt_bytes(vm.total)}
        if installed and installed > vm.total:
            info["硬體保留"] = _fmt_bytes(installed - vm.total)
        reg.add_hardware(Hardware("mem", "memory", "記憶體", self.key, order=20, info=info))
        for sid, nm, kind, unit, role in [
            ("sys/mem/used_pct", "記憶體使用率", "usage", "%", "usage"),
            ("sys/mem/used", "使用中", "memory", "B", "used"),
            ("sys/mem/available", "可用", "memory", "B", "available"),
            ("sys/mem/total", "總計", "memory", "B", "total"),
            ("sys/mem/committed", "已認可", "memory", "B", "committed"),
            ("sys/mem/commit_limit", "認可上限", "memory", "B", "commit_limit"),
            ("sys/mem/cached", "已快取", "memory", "B", "cached"),
            ("sys/mem/modified", "已修改", "memory", "B", "modified"),
            ("sys/mem/paged", "分頁集區", "memory", "B", "paged"),
            ("sys/mem/nonpaged", "非分頁集區", "memory", "B", "nonpaged"),
            ("sys/mem/swap_pct", "分頁檔使用率", "usage", "%", "swap"),
        ]:
            reg.add_sensor(Sensor(sid, "mem", nm, kind, unit, self.key, role))

        # ---- 磁碟（硬體由 storage provider 先登錄；此處補上活動與傳輸速率）
        self.disks: dict[str, int] = {}          # 執行個體名稱（編號 + 磁碟機代號）→ 磁碟編號
        self.disk_miss: dict[int, int] = {}      # 磁碟編號 → 連續幾次取樣沒看到
        self.tick = 0
        self.disk_rescan = False                 # 靜態資訊載入後，請取樣執行緒補上分頁檔等資訊
        self._sync_disks(force=True)

        # ---- 網路
        self.nics: dict[str, str] = {}           # 連線名稱 → 硬體 id（改動時換成新的 dict，查詢型號的執行緒也會讀）
        self.nic_miss: dict[str, int] = {}       # 連線名稱 → 連續幾次取樣沒看到
        self.netadapters: dict[str, dict] = {}   # 連線名稱 → 型號等靜態資訊
        self.net_prev = psutil.net_io_counters(pernic=True)
        self.net_prev_t = time.time()
        self._scan_nics()

        # ---- ACPI 熱區
        self.tz_names: dict[str, str] = {}
        if self.has_tz:
            self._scan_tz()

        self.ok = True
        self.status = "運作中"
        threading.Thread(target=self._load_static, daemon=True).start()

    # ------------------------------------------------------------ 靜態資訊
    def _cpu_name(self) -> str:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            return "CPU"

    def _cpu_base_mhz(self) -> int:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return int(winreg.QueryValueEx(k, "~MHz")[0])
        except OSError:
            return 0

    def _installed_mem(self) -> int:
        kb = ctypes.c_ulonglong(0)
        try:
            if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kb)):
                return kb.value * 1024
        except Exception:  # noqa: BLE001
            pass
        return 0

    def _load_static(self) -> None:
        d = run_cim()
        if not d:
            return
        bios = d.get("bios") or {}
        m = re.search(r"/Date\((\d+)\)/", str(bios.get("ReleaseDate") or ""))
        if m:
            bios["ReleaseDate"] = time.strftime("%Y-%m-%d", time.localtime(int(m.group(1)) / 1000))
        self.reg.extra["system"] = {
            "os": d.get("os"), "board": d.get("board"), "bios": bios,
        }
        cpu = d.get("cpu") or {}
        info = {}
        if d.get("sockets"):
            info["插槽"] = str(d["sockets"])
        if cpu.get("SocketDesignation"):
            info["插槽型式"] = cpu["SocketDesignation"]
        levels = {3: 0, 4: 0, 5: 0}
        for c in _as_list(d.get("cache")):
            lv = c.get("Level")
            if lv in levels and c.get("InstalledSize"):
                levels[lv] += int(c["InstalledSize"])
        if levels[3]:
            info["L1 快取"] = _fmt_bytes(levels[3] * 1024)
        if cpu.get("L2CacheSize"):
            info["L2 快取"] = _fmt_bytes(int(cpu["L2CacheSize"]) * 1024)
        if cpu.get("L3CacheSize"):
            info["L3 快取"] = _fmt_bytes(int(cpu["L3CacheSize"]) * 1024)
        v = cpu.get("VirtualizationFirmwareEnabled")
        if v is not None:
            info["虛擬化"] = "已啟用" if v else "已停用"
        self.reg.update_info("cpu0", info)

        mems = _as_list(d.get("mem"))
        if mems:
            m0 = mems[0]
            minfo = {}
            spd = m0.get("ConfiguredClockSpeed") or m0.get("Speed")
            if spd:
                minfo["速度"] = f"{spd} MT/s"
            slots_total = sum(int(s.get("MemoryDevices") or 0) for s in _as_list(d.get("slots")))
            minfo["已使用的插槽"] = f"{len(mems)} / {slots_total}" if slots_total else str(len(mems))
            ff = FORM_FACTORS.get(m0.get("FormFactor"), None)
            if ff:
                minfo["尺寸規格"] = ff
            mt = MEM_TYPES.get(m0.get("SMBIOSMemoryType"))
            if mt:
                minfo["類型"] = mt
            mods = []
            for m in mems:
                cap = int(m.get("Capacity") or 0)
                mods.append(f"{m.get('DeviceLocator', '?')}: {_fmt_bytes(cap)} {(m.get('Manufacturer') or '').strip()} {(m.get('PartNumber') or '').strip()}".strip())
            minfo["模組"] = "\n".join(mods)
            self.reg.update_info("mem", minfo)

        self.reg.extra["gpus_cim"] = _as_list(d.get("gpu"))
        self.pagefiles = [p.get("Name", "") for p in _as_list(d.get("pagefile"))]
        self._apply_nic_info(d)
        self.disk_rescan = True

    # ------------------------------------------------------------ 磁碟
    def _sync_disks(self, force: bool = False) -> None:
        """讓登錄的磁碟與目前接著的一致：新接上的加入、拔掉的移除、磁碟機代號改變的更新。"""
        # 佇列長度是瞬時值計數器，第一次取樣就有執行個體清單
        now = {inst: p for inst in self.q.array("disk_qlen") if (p := _parse_disk(inst))}
        if not now:
            return                               # 計數器暫時讀不到，不能當成磁碟全部拔掉
        present = {n for n, _ in now.values()}
        changed = False
        for n in set(self.disks.values()) - present:
            self.disk_miss[n] = self.disk_miss.get(n, 0) + 1
            if self.disk_miss[n] >= DISK_GONE_TICKS:
                self.disks = {i: k for i, k in self.disks.items() if k != n}
                del self.disk_miss[n]
                self.reg.remove_hardware(f"disk{n}")
                log.info("disk %d removed", n)
                changed = True
        for n in present:
            self.disk_miss.pop(n, None)
        # 同一顆磁碟換了磁碟機代號（例如 "3" → "3 F:"）：去掉舊的名稱
        stale = [i for i, n in self.disks.items() if n in present and i not in now]
        if stale:
            self.disks = {i: n for i, n in self.disks.items() if i not in stale}
        for inst, (n, letters) in now.items():
            hid = f"disk{n}"
            if inst in self.disks and f"sys/{hid}/read" in self.reg.sensors and not force:
                continue
            changed = True
            self.disks[inst] = n
            if hid not in self.reg.hardware:
                self.reg.add_hardware(Hardware(hid, "disk", f"磁碟 {n}", self.key, order=30 + n))
            info = {"磁碟機代號": letters or "—", "系統磁碟": "是" if "C:" in letters.upper() else "否"}
            pfs = getattr(self, "pagefiles", None)
            if pfs is not None:
                info["分頁檔"] = "是" if any(p[:2].upper() in letters.upper() for p in pfs if p) else "否"
            used, total = _volume_usage(letters)
            if total:
                info["已格式化"] = _fmt_bytes(total)
                info["已用空間"] = f"{_fmt_bytes(used)}（{used / total * 100:.0f}%）"
            self.reg.update_info(hid, info)
            reg = self.reg
            reg.add_sensor(Sensor(f"sys/disk{n}/active", hid, "使用中時間", "usage", "%", self.key, "active"))
            reg.add_sensor(Sensor(f"sys/disk{n}/read", hid, "讀取速度", "throughput", "B/s", self.key, "read"))
            reg.add_sensor(Sensor(f"sys/disk{n}/write", hid, "寫入速度", "throughput", "B/s", self.key, "write"))
            reg.add_sensor(Sensor(f"sys/disk{n}/resp", hid, "平均回應時間", "time", "ms", self.key, "resp", 2))
            reg.add_sensor(Sensor(f"sys/disk{n}/queue", hid, "佇列長度", "count", "", self.key, "queue", 0))
        if changed or self.tick % 30 == 0:
            self._update_space()

    def _update_space(self) -> None:
        """每顆實體磁碟上所有磁碟區的已用／總容量，給磁碟健康頁使用。

        數值放在 extra（隨 /api/disks 送出），不寫進硬體資訊，以免每次容量變動都讓前端重建畫面。
        """
        space = {}
        for inst, n in self.disks.items():
            letters = _parse_disk(inst)[1]
            used, total = _volume_usage(letters)
            space[f"disk{n}"] = {"letters": letters, "used": used, "total": total}
        self.reg.extra["disk_space"] = space

    # ------------------------------------------------------------ 網路
    _NIC_SKIP = re.compile(r"loopback|isatap|teredo|6to4|pseudo", re.I)

    def _apply_nic_info(self, d: dict) -> None:
        """把查到的型號、連線類型補到網路介面卡上。"""
        found = {a["NetConnectionID"]: a for a in _as_list(d.get("netadapters")) if a.get("NetConnectionID")}
        self.netadapters = {**self.netadapters, **found}
        for nic, hid in self.nics.items():
            a = self.netadapters.get(nic)
            if a:
                self.reg.update_info(hid, {"介面卡名稱": a.get("Name", ""), "連線類型": a.get("AdapterType") or ""})

    def _drop_nics(self, cur: dict) -> None:
        """移除已經不存在的網路介面卡（拔掉 USB 網卡、停用、VPN 關閉）。

        只是沒有連線（網路線鬆脫、路由器重開、Wi-Fi 中斷）的介面卡仍在清單中，卡片與歷史都保留。
        """
        if not cur:
            return
        for name in [n for n in self.nics if n not in cur]:
            self.nic_miss[name] = self.nic_miss.get(name, 0) + 1
            if self.nic_miss[name] >= NIC_GONE_TICKS:
                self.reg.remove_hardware(self.nics[name])
                self.nics = {n: h for n, h in self.nics.items() if n != name}
                log.info("network adapter removed: %s", name)
        self.nic_miss = {n: c for n, c in self.nic_miss.items() if n in self.nics and n not in cur}

    def _scan_nics(self) -> None:
        added = []
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
        for name, st in stats.items():
            if name in self.nics or not st.isup or self._NIC_SKIP.search(name):
                continue
            c = self.net_prev.get(name)
            if c is None:
                continue
            hid = "net:" + name
            self.nics = {**self.nics, name: hid}
            added.append(name)
            ipv4 = [a.address for a in addrs.get(name, []) if a.family == 2]
            ipv6 = [a.address for a in addrs.get(name, []) if a.family == 23 and not a.address.startswith("fe80")]
            kind = "Wi-Fi" if re.search(r"wi-?fi|wlan|wireless|無線", name, re.I) else (
                "藍牙" if re.search(r"bluetooth|藍牙", name, re.I) else (
                    "虛擬" if re.search(r"vethernet|virtual|vmware|vbox|hyper-v|wsl|tap|tun|vpn", name, re.I) else "乙太網路"))
            info = {"類型": kind, "連線速度": f"{st.speed} Mbps" if st.speed else "—"}
            if ipv4:
                info["IPv4 位址"] = ", ".join(ipv4)
            if ipv6:
                info["IPv6 位址"] = ", ".join(ipv6[:2])
            order = 60 if kind in ("乙太網路", "Wi-Fi") else 70
            self.reg.add_hardware(Hardware(hid, "network", name, self.key, order=order, info=info))
            self.reg.add_sensor(Sensor(f"sys/net/{name}/send", hid, "傳送", "throughput", "bps", self.key, "send", 0))
            self.reg.add_sensor(Sensor(f"sys/net/{name}/recv", hid, "接收", "throughput", "bps", self.key, "recv", 0))
        if added and self.tick:                  # 程式啟動後才出現的；啟動時的由 _load_static 一起查
            log.info("network adapter connected: %s", ", ".join(added))
            if all(n in self.netadapters for n in added):
                self._apply_nic_info({})         # 之前看過的（拔掉又接回）：直接沿用
            else:
                threading.Thread(target=lambda: self._apply_nic_info(run_cim(_NIC_SCRIPT)), daemon=True,
                                 name="nic-info").start()

    # ------------------------------------------------------------ ACPI
    def _scan_tz(self) -> None:
        tz = self.q.array("tz")
        if not tz:
            return
        if "acpi" not in self.reg.hardware:
            self.reg.add_hardware(Hardware("acpi", "motherboard", "ACPI 熱區（主機板韌體回報）", "acpi", order=80, info={
                "說明": "由 BIOS/ACPI 提供的溫度，通常更新慢且不代表 CPU 核心溫度",
            }))
        for inst in tz:
            if inst in self.tz_names:
                continue
            sid = f"acpi/{inst}"
            self.tz_names[inst] = sid
            label = inst.strip(chr(92))
            self.reg.add_sensor(Sensor(sid, "acpi", f"熱區 {label}", "temperature", "°C", "acpi"))
            if self.has_tz_passive:
                self.reg.add_sensor(Sensor(f"{sid}/passive", "acpi", f"熱區 {label} 降頻上限", "level", "%", "acpi",
                                           "passive" if len(self.tz_names) == 1 else None, 0))

    # ------------------------------------------------------------ 取樣
    def poll(self, out: dict[str, float]) -> None:
        q = self.q
        q.collect()
        self.tick += 1

        v = q.value("cpu_util")
        if v is not None:
            out["sys/cpu/usage"] = min(100.0, max(0.0, v))
        for inst, val in q.array("cpu_util_lp").items():
            m = re.match(r"^\d+,(\d+)$", inst)
            if m:
                out[f"sys/cpu/lp{m.group(1)}"] = min(100.0, max(0.0, val))
        perf, freq = q.value("cpu_perf"), q.value("cpu_freq")
        if perf is not None and freq:
            out["sys/cpu/clock"] = freq * perf / 100.0
        for k in ("processes", "threads", "handles"):
            v = q.value(k)
            if v is not None:
                out[f"sys/cpu/{k}"] = v
        out["sys/cpu/uptime"] = time.time() - psutil.boot_time()

        vm = psutil.virtual_memory()
        out["sys/mem/used_pct"] = vm.percent
        out["sys/mem/used"] = vm.total - vm.available
        out["sys/mem/available"] = vm.available
        out["sys/mem/total"] = vm.total
        for k, sid in (("commit", "committed"), ("commit_limit", "commit_limit"), ("modified", "modified"),
                       ("pool_paged", "paged"), ("pool_nonpaged", "nonpaged")):
            v = q.value(k)
            if v is not None:
                out[f"sys/mem/{sid}"] = v
        sb = [q.value(k) for k in ("standby_core", "standby_normal", "standby_reserve", "modified")]
        if all(x is not None for x in sb):
            out["sys/mem/cached"] = sum(sb)
        try:
            out["sys/mem/swap_pct"] = psutil.swap_memory().percent
        except Exception:  # noqa: BLE001
            pass

        force, self.disk_rescan = self.disk_rescan, False
        self._sync_disks(force)
        idle = q.array("disk_idle")
        rd, wr, rs, ql = q.array("disk_read"), q.array("disk_write"), q.array("disk_resp"), q.array("disk_qlen")
        for inst, n in self.disks.items():
            if inst in idle:
                out[f"sys/disk{n}/active"] = min(100.0, max(0.0, 100.0 - idle[inst]))
            if inst in rd:
                out[f"sys/disk{n}/read"] = rd[inst]
            if inst in wr:
                out[f"sys/disk{n}/write"] = wr[inst]
            if inst in rs:
                out[f"sys/disk{n}/resp"] = rs[inst] * 1000.0
            if inst in ql:
                out[f"sys/disk{n}/queue"] = ql[inst]

        now = time.time()
        cur = psutil.net_io_counters(pernic=True)
        dt = max(1e-3, now - self.net_prev_t)
        for name, hid in self.nics.items():
            a, b = self.net_prev.get(name), cur.get(name)
            if a and b:
                out[f"sys/net/{name}/send"] = max(0, b.bytes_sent - a.bytes_sent) * 8 / dt
                out[f"sys/net/{name}/recv"] = max(0, b.bytes_recv - a.bytes_recv) * 8 / dt
        appeared = cur.keys() - self.net_prev.keys()
        self.net_prev, self.net_prev_t = cur, now
        self._drop_nics(cur)
        if appeared or self.tick % 5 == 0:
            self._scan_nics()

        if self.has_tz:
            if self.tick % 60 == 1:
                self._scan_tz()
            for inst, val in q.array("tz").items():
                sid = self.tz_names.get(inst)
                if sid and val > 0:
                    out[sid] = val / 10.0 - 273.15
            if self.has_tz_passive:
                for inst, val in q.array("tz_passive").items():
                    sid = self.tz_names.get(inst)
                    if sid and 0 <= val <= 100:
                        out[f"{sid}/passive"] = val
        if self.has_limit:
            v = q.value("cpu_limit")
            if v is not None and 0 <= v <= 100:
                out["sys/cpu/perf_limit"] = v

    def stop(self) -> None:
        try:
            self.q.close()
        except Exception:  # noqa: BLE001
            pass
