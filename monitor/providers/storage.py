"""實體磁碟資訊與 SMART 健康度：
- NVMe：透過 IOCTL_STORAGE_QUERY_PROPERTY 讀取 SMART/Health 記錄（一般權限即可）
- SATA/ATA：透過 SMART_RCV_DRIVE_DATA 讀取 SMART 屬性（需系統管理員權限）
並推估剩餘壽命。
"""
from __future__ import annotations

import json
import logging
import struct
import time
from pathlib import Path

from ..core import Hardware, Provider, Sensor
from ..winapi import close_handle, ioctl, is_admin, open_device

log = logging.getLogger("monitor")

IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0
SMART_RCV_DRIVE_DATA = 0x0007C088
GENERIC_RW = 0xC0000000

BUS_TYPES = {1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "1394", 5: "SSA", 6: "Fibre Channel", 7: "USB", 8: "RAID",
             9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC", 14: "Virtual", 15: "File Backed Virtual",
             16: "Storage Spaces", 17: "NVMe", 18: "SCM", 19: "UFS"}

NVME_CRITICAL_BITS = [
    (0, "可用備用空間低於門檻", "bad"),
    (1, "溫度超出門檻", "caution"),
    (2, "NVM 子系統可靠度下降", "bad"),
    (3, "媒體已進入唯讀模式", "bad"),
    (4, "揮發性記憶體備援裝置失效", "bad"),
    (5, "持久記憶體區域唯讀", "bad"),
]

ATA_NAMES = {
    1: "讀取錯誤率 Raw Read Error Rate", 2: "傳輸效能 Throughput Performance", 3: "旋轉啟動時間 Spin-Up Time",
    4: "啟動/停止次數 Start/Stop Count", 5: "重新配置磁區數 Reallocated Sectors", 7: "尋軌錯誤率 Seek Error Rate",
    8: "尋軌效能 Seek Time Performance", 9: "通電時數 Power-On Hours", 10: "旋轉重試次數 Spin Retry Count",
    11: "校正重試次數 Calibration Retry", 12: "通電次數 Power Cycle Count", 13: "軟讀取錯誤率 Soft Read Error Rate",
    160: "無法修正的磁區 Uncorrectable Sector Count", 161: "有效備用區塊 Valid Spare Blocks",
    163: "初始壞區塊 Initial Bad Blocks", 164: "總抹除次數 Total Erase Count", 165: "最大抹除次數 Max Erase Count",
    166: "最小抹除次數 Min Erase Count", 167: "平均抹除次數 Average Erase Count", 168: "最大抹除額定 Max Erase Rating",
    169: "剩餘壽命 Remaining Life %", 170: "可用保留空間 Available Reserved Space", 171: "程式化失敗 Program Fail Count",
    172: "抹除失敗 Erase Fail Count", 173: "磨損平均次數 Wear Leveling Count", 174: "意外斷電次數 Unexpected Power Loss",
    175: "程式化失敗（最差晶粒） Program Fail Count (Worst Die)", 176: "抹除失敗（晶片） Erase Fail Count (Chip)",
    177: "磨損平均次數 Wear Leveling Count", 178: "已用保留區塊（晶片） Used Reserved Block (Chip)",
    179: "已用保留區塊 Used Reserved Block Count", 180: "未用保留區塊 Unused Reserved Block Count",
    181: "程式化失敗 Program Fail Count", 182: "抹除失敗 Erase Fail Count", 183: "執行期壞區塊 Runtime Bad Block",
    184: "端對端錯誤 End-to-End Error", 187: "回報無法修正錯誤 Reported Uncorrectable", 188: "命令逾時 Command Timeout",
    189: "高飛寫入 High Fly Writes", 190: "氣流溫度 Airflow Temperature", 191: "G-Sense 錯誤率 G-Sense Error Rate",
    192: "斷電收回次數 Power-off Retract", 193: "載入/卸載次數 Load/Unload Cycle", 194: "溫度 Temperature",
    195: "硬體 ECC 修復 Hardware ECC Recovered", 196: "重新配置事件 Reallocation Event Count",
    197: "待定磁區數 Current Pending Sector", 198: "無法修正磁區數 Offline Uncorrectable", 199: "UltraDMA CRC 錯誤 CRC Error Count",
    200: "寫入錯誤率 Write Error Rate", 202: "剩餘壽命 Percent Lifetime Remaining", 206: "飛行高度 Flying Height",
    210: "成功 RAIN 修復 Successful RAIN Recovery", 220: "磁碟偏移 Disk Shift", 222: "載入時數 Loaded Hours",
    223: "載入重試 Load/Unload Retry", 224: "載入摩擦 Load Friction", 225: "載入/卸載次數 Load/Unload Cycle",
    226: "載入時間 Load-in Time", 230: "GMR 磁頭振幅 / 磁碟壽命", 231: "SSD 剩餘壽命 SSD Life Left",
    232: "可用保留空間 Available Reserved Space", 233: "媒體磨損指標 Media Wearout Indicator",
    234: "平均/最大抹除次數 Average/Max Erase Count", 235: "良好區塊數 Good Block Count",
    240: "磁頭飛行時數 Head Flying Hours", 241: "總寫入量 Total LBAs Written", 242: "總讀取量 Total LBAs Read",
    243: "總寫入量（擴充） Total LBAs Written Expanded", 244: "總讀取量（擴充） Total LBAs Read Expanded",
    249: "NAND 寫入量 NAND Writes (1GiB)", 250: "讀取錯誤重試率 Read Error Retry Rate",
    251: "最小剩餘備用 Minimum Spares Remaining", 252: "新增壞區塊 Newly Added Bad Flash Block",
    254: "自由落體保護 Free Fall Protection",
}
# 代表「剩餘壽命 %」的 SMART 屬性（取目前值），依優先序
ATA_LIFE_ATTRS = [231, 169, 202, 233, 177, 173, 232]


def _cstr(buf: bytes, off: int) -> str:
    if off <= 0 or off >= len(buf):
        return ""
    end = buf.find(b"\0", off)
    return buf[off:end if end >= 0 else len(buf)].decode("ascii", "replace").strip()


def _ident_str(b: bytes) -> str:
    """NVMe Identify 的文字欄位（ASCII，尾端補空白）；含有無法顯示的位元組（包括開頭的 NUL）時回傳空字串。"""
    b = b.rstrip(b" \0").lstrip(b" ")
    return b.decode("ascii") if all(32 <= c < 127 for c in b) else ""


def _u128(b: bytes, off: int) -> int:
    return int.from_bytes(b[off:off + 16], "little")


class DiskState:
    def __init__(self, n: int) -> None:
        self.n = n
        self.hw = f"disk{n}"
        self.path = f"\\\\.\\PhysicalDrive{n}"
        self.model = ""
        self.serial = ""
        self.firmware = ""
        self.old_key = ""         # 1.10.6 以前記錄磁碟歷史用的索引（見 _describe）
        self.vendor = ""
        self.bus = ""
        self.is_ssd: bool | None = None
        self.size = 0
        self.protocol = ""        # NVMe / ATA / 其他
        self.detail: dict = {}
        self.temp_sensors: list[int] = []
        self.ident: tuple | None = None    # 裝置描述（介面、型號、序號），用來分辨同一編號是否換成另一顆磁碟
        self.missed = 0                    # 連續幾次偵測打不開


class StorageProvider(Provider):
    key = "smart"
    title = "磁碟 SMART"
    description = "讀取每顆磁碟的 SMART 健康資訊：剩餘壽命、溫度、通電時數、總寫入量等。"
    poll_every = 5

    def __init__(self, reg, settings, data_dir: Path) -> None:
        super().__init__(reg, settings)
        self.data_dir = data_dir
        self.hist_path = data_dir / "disk_history.json"
        self.disks: list[DiskState] = []
        self.admin = is_admin()
        try:
            self.hist = json.loads(self.hist_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            self.hist = {}

    # ------------------------------------------------------------ 偵測
    def start(self) -> None:
        self.ok = True
        out: dict[str, float] = {}
        self.poll(out)
        self.last = out

    def _scan(self) -> None:
        """比對目前接著的磁碟：新接上的加入，拔掉的（或同一編號換成另一顆）移除。"""
        known = {d.n: d for d in self.disks}
        last = max([8, *known])
        disks: list[DiskState] = []
        misses = 0
        for n in range(32):
            d = known.get(n)
            h = open_device(f"\\\\.\\PhysicalDrive{n}")
            if not h:
                misses += 1
                if d is not None:
                    d.missed += 1
                    if d.missed < 2 and d.hw in self.reg.hardware:
                        disks.append(d)             # 只有一次打不開：可能是暫時的，下次再確認
                    elif self.reg.remove_hardware(d.hw):
                        log.info("disk %d removed (%s)", n, d.model)
                if misses > 6 and n > last:
                    break
                continue
            try:
                ident = self._identity(h)
                if d is not None and ident is not None and d.ident is not None and ident != d.ident:
                    self.reg.remove_hardware(d.hw)  # 同一編號換成另一顆磁碟：舊的歷史與統計不能混用
                    d = None
                if d is None:
                    d = DiskState(n)
                    d.ident = ident
                    self._describe(h, d)
                    self._register(d)
                    if known:                       # 程式啟動後才接上的
                        log.info("disk %d connected (%s)", n, d.model)
                elif d.hw in self.reg.hardware and f"smart/{d.hw}/temp" not in self.reg.sensors:
                    self._register(d)               # 很快拔掉又接回同一顆：系統來源已重新登錄，補上 SMART 的部分
                d.missed = 0
                disks.append(d)
            finally:
                close_handle(h)
        self.disks = disks

    def _register(self, d: DiskState) -> None:
        kind = "SSD" if d.is_ssd else ("HDD" if d.is_ssd is False else "未知")
        info = {
            "型號": d.model or "—", "類型": f"{kind}（{d.protocol or d.bus}）",
            "介面": d.bus or "—", "容量": _gb(d.size), "韌體": d.firmware or "—",
        }
        old = self.reg.hardware.get(d.hw)
        if old is not None:                         # 系統來源先登錄了：保留磁碟機代號等資訊
            info = {**info, **old.info}
        self.reg.add_hardware(Hardware(d.hw, "disk", d.model or f"磁碟 {d.n}", self.key, order=30 + d.n, info=info))
        d.temp_sensors = []
        self.reg.add_sensor(Sensor(f"smart/disk{d.n}/temp", d.hw, "磁碟溫度", "temperature", "°C", self.key, "temp", 0))
        self.reg.add_sensor(Sensor(f"smart/disk{d.n}/life", d.hw, "剩餘壽命", "level", "%", self.key, "life", 0))
        self.reg.add_sensor(Sensor(f"smart/disk{d.n}/written", d.hw, "總寫入量", "data", "B", self.key, "written", 0))
        self.reg.add_sensor(Sensor(f"smart/disk{d.n}/readtotal", d.hw, "總讀取量", "data", "B", self.key, "readtotal", 0))
        self.reg.add_sensor(Sensor(f"smart/disk{d.n}/poh", d.hw, "通電時數", "time", "h", self.key, "poh", 0))

    def _update_status(self) -> None:
        n_smart = sum(1 for d in self.disks if d.detail.get("smart_ok"))
        self.status = f"運作中（{len(self.disks)} 顆磁碟，{n_smart} 顆可讀 SMART）"
        need_admin = [d for d in self.disks if not d.detail.get("smart_ok") and d.protocol == "ATA" and not self.admin]
        self.detail = "SATA 磁碟的 SMART 需以系統管理員身分執行才能讀取。" if need_admin else ""

    @staticmethod
    def _identity(h) -> tuple | None:
        """STORAGE_DEVICE_DESCRIPTOR → (介面代碼, 廠商, 產品, 韌體, 序號)；由系統快取，不會喚醒休眠中的硬碟。"""
        raw = ioctl(h, IOCTL_STORAGE_QUERY_PROPERTY, struct.pack("<II", 0, 0) + b"\0" * 4, 1024)
        if not raw or len(raw) < 36:
            return None
        v_off, p_off, r_off, s_off, bus = struct.unpack_from("<IIIII", raw, 12)
        return bus, _cstr(raw, v_off), _cstr(raw, p_off), _cstr(raw, r_off), _cstr(raw, s_off).rstrip(".")

    def _describe(self, h, d: DiskState) -> None:
        if d.ident:
            bus, d.vendor, product, d.firmware, d.serial = d.ident
            d.model = " ".join(x for x in (d.vendor, product) if x).strip()
            d.bus = BUS_TYPES.get(bus, f"未知({bus})")
            d.protocol = "NVMe" if bus == 17 else ("ATA" if bus in (3, 11) else d.bus)
        # 尋道懲罰 → 判斷 SSD / HDD
        raw = ioctl(h, IOCTL_STORAGE_QUERY_PROPERTY, struct.pack("<II", 7, 0) + b"\0" * 4, 64)
        if raw and len(raw) >= 9:
            d.is_ssd = raw[8] == 0
        if d.protocol == "NVMe":
            d.is_ssd = True
        # 容量
        raw = ioctl(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, b"", 256)
        if raw and len(raw) >= 32:
            d.size = struct.unpack_from("<q", raw, 24)[0]
        # NVMe Identify Controller（取得完整型號／序號／韌體）
        if d.protocol == "NVMe":
            ident = self._nvme_query(h, data_type=1, value=1, length=4096) or b""
            # 有些電腦的 Windows 對這個查詢回傳的是 Identify Namespace（容量等數字），不是控制器資訊。
            # 1.10.6 以前直接當成文字，型號、序號會變成亂碼；現在型號不是正常文字時，就沿用上面裝置描述的內容。
            # old_key 是舊版會算出的歷史索引，用來把舊記錄接到正確的名稱（_update_estimates）。
            d.old_key = "|".join(ident[a:b].decode("ascii", "replace").strip() or cur
                                 for a, b, cur in ((24, 64, d.model), (4, 24, d.serial)))
            model = _ident_str(ident[24:64])
            if model:
                d.model = model
                d.serial = _ident_str(ident[4:24]) or d.serial
                d.firmware = _ident_str(ident[64:72]) or d.firmware
            else:
                d.model = d.model.removeprefix("NVMe ")   # 裝置描述的廠商欄位只寫「NVMe」，不是型號的一部分

    # ------------------------------------------------------------ NVMe
    @staticmethod
    def _nvme_query(h, data_type: int, value: int, length: int, sub: int = 0) -> bytes | None:
        # STORAGE_PROPERTY_QUERY(PropertyId=StorageDeviceProtocolSpecificProperty(50), PropertyStandardQuery)
        # + STORAGE_PROTOCOL_SPECIFIC_DATA(ProtocolTypeNvme=3, DataType, RequestValue, SubValue, Offset=40, Length)
        spd = struct.pack("<IIIIIIIIII", 3, data_type, value, sub, 40, length, 0, 0, 0, 0)
        inbuf = struct.pack("<II", 50, 0) + spd
        raw = ioctl(h, IOCTL_STORAGE_QUERY_PROPERTY, inbuf + b"\0" * length, len(inbuf) + length)
        if not raw or len(raw) < 48 + 2:
            return None
        # STORAGE_PROTOCOL_DATA_DESCRIPTOR: Version, Size, ProtocolSpecificData(40)
        off, ln = struct.unpack_from("<II", raw, 8 + 16)
        start = 8 + off
        return raw[start:start + ln] if ln else raw[48:48 + length]

    def _read_nvme(self, d: DiskState, out: dict) -> None:
        h = open_device(d.path)
        if not h:
            return
        try:
            log_page = self._nvme_query(h, data_type=2, value=2, length=512)
            temp_prop = self._temp_property(h)
        finally:
            close_handle(h)
        if not log_page or len(log_page) < 232:
            d.detail.update({"smart_ok": False, "note": "此 NVMe 磁碟不支援透過 Windows 讀取 SMART 記錄"})
            return
        b = log_page
        cw = b[0]
        temp_c = struct.unpack_from("<H", b, 1)[0] - 273
        spare, spare_th, used = b[3], b[4], b[5]
        du_read, du_write = _u128(b, 32), _u128(b, 48)
        poh, cycles, unsafe = _u128(b, 128), _u128(b, 112), _u128(b, 144)
        media_err, err_log = _u128(b, 160), _u128(b, 176)
        busy_min = _u128(b, 96)
        warn_time, crit_time = struct.unpack_from("<II", b, 192)
        sensors = [struct.unpack_from("<H", b, 200 + 2 * i)[0] for i in range(8)]
        host_reads, host_writes = _u128(b, 64), _u128(b, 80)

        life = max(0, 100 - used)
        written = du_write * 512_000
        readb = du_read * 512_000
        level, reasons = "good", []
        for bit, text, lv in NVME_CRITICAL_BITS:
            if cw & (1 << bit):
                reasons.append(text)
                level = _worse(level, lv)
        if spare < spare_th:
            reasons.append("可用備用空間低於門檻")
            level = "bad"
        if media_err > 0:
            reasons.append(f"媒體與資料完整性錯誤 {media_err} 次")
            level = _worse(level, "caution")
        if life <= 10:
            reasons.append(f"剩餘壽命僅 {life}%")
            level = _worse(level, "caution" if life > 0 else "bad")

        out[f"smart/disk{d.n}/temp"] = temp_c
        out[f"smart/disk{d.n}/life"] = life
        out[f"smart/disk{d.n}/written"] = written
        out[f"smart/disk{d.n}/readtotal"] = readb
        out[f"smart/disk{d.n}/poh"] = poh
        for i, k in enumerate(sensors):
            if k:
                sid = f"smart/disk{d.n}/temp{i + 1}"
                if i + 1 not in d.temp_sensors:
                    d.temp_sensors.append(i + 1)
                    self.reg.add_sensor(Sensor(sid, d.hw, f"溫度感測器 {i + 1}", "temperature", "°C", self.key, None, 0))
                out[sid] = k - 273

        fields = [
            ("嚴重警告 Critical Warning", f"0x{cw:02X}" + ("（無）" if cw == 0 else "")),
            ("綜合溫度 Composite Temperature", f"{temp_c} °C"),
            ("可用備用空間 Available Spare", f"{spare} %"),
            ("備用空間門檻 Available Spare Threshold", f"{spare_th} %"),
            ("已使用壽命 Percentage Used", f"{used} %"),
            ("資料讀取量 Data Units Read", f"{du_read:,}（{_tb(readb)}）"),
            ("資料寫入量 Data Units Written", f"{du_write:,}（{_tb(written)}）"),
            ("主機讀取命令 Host Read Commands", f"{host_reads:,}"),
            ("主機寫入命令 Host Write Commands", f"{host_writes:,}"),
            ("控制器忙碌時間 Controller Busy Time", f"{busy_min:,} 分鐘"),
            ("通電次數 Power Cycles", f"{cycles:,}"),
            ("通電時數 Power On Hours", f"{poh:,} 小時"),
            ("不安全關機 Unsafe Shutdowns", f"{unsafe:,}"),
            ("媒體錯誤 Media and Data Integrity Errors", f"{media_err:,}"),
            ("錯誤記錄筆數 Error Log Entries", f"{err_log:,}"),
            ("警告溫度時間 Warning Temp Time", f"{warn_time:,} 分鐘"),
            ("嚴重溫度時間 Critical Temp Time", f"{crit_time:,} 分鐘"),
        ]
        for i, k in enumerate(sensors):
            if k:
                fields.append((f"溫度感測器 {i + 1}", f"{k - 273} °C"))
        d.detail = {
            "smart_ok": True, "protocol": "NVMe", "health": level, "reasons": reasons, "life": life,
            "temp": temp_c, "poh": poh, "power_cycles": cycles, "unsafe_shutdowns": unsafe,
            "written": written, "read": readb, "media_errors": media_err, "spare": spare,
            "spare_threshold": spare_th, "used": used, "fields": fields,
            "warn_temp": temp_prop.get("warn") if temp_prop else None,
            "crit_temp": temp_prop.get("crit") if temp_prop else None,
        }

    @staticmethod
    def _temp_property(h) -> dict | None:
        # StorageDeviceTemperatureProperty (52)
        raw = ioctl(h, IOCTL_STORAGE_QUERY_PROPERTY, struct.pack("<II", 52, 0) + b"\0" * 4, 512)
        if not raw or len(raw) < 24:
            return None
        crit, warn, count = struct.unpack_from("<hhH", raw, 8)
        valid = lambda t: -40 < t < 150 and t != 0  # noqa: E731  -32768 等值代表「不支援」
        temps = []
        for i in range(min(count, 16)):
            off = 24 + i * 16
            if off + 4 <= len(raw):
                t = struct.unpack_from("<h", raw, off + 2)[0]
                if valid(t):
                    temps.append(t)
        return {"crit": crit if valid(crit) else None, "warn": warn if valid(warn) else None, "temps": temps}

    # ------------------------------------------------------------ ATA / SATA
    def _read_ata(self, d: DiskState, out: dict) -> None:
        temp_prop = None
        h0 = open_device(d.path)
        if h0:
            try:
                temp_prop = self._temp_property(h0)
            finally:
                close_handle(h0)
        if temp_prop and temp_prop["temps"]:
            out[f"smart/disk{d.n}/temp"] = temp_prop["temps"][0]
        if not self.admin:
            d.detail = {"smart_ok": False, "protocol": "ATA", "health": "unknown",
                        "note": "SATA 磁碟需以系統管理員身分執行才能讀取 SMART 屬性。",
                        "temp": temp_prop["temps"][0] if temp_prop and temp_prop["temps"] else None}
            return
        h = open_device(d.path, GENERIC_RW)
        if not h:
            d.detail = {"smart_ok": False, "protocol": "ATA", "health": "unknown", "note": "無法開啟磁碟裝置"}
            return
        try:
            attrs = self._ata_cmd(h, 0xD0)
            thr = self._ata_cmd(h, 0xD1)
        finally:
            close_handle(h)
        if not attrs:
            d.detail = {"smart_ok": False, "protocol": "ATA", "health": "unknown",
                        "note": "此磁碟（或其控制器／USB 外接盒）不支援 SMART 讀取"}
            return
        thresholds = {}
        if thr:
            for i in range(30):
                o = 2 + i * 12
                aid = thr[o]
                if aid:
                    thresholds[aid] = thr[o + 1]
        table = []
        by_id = {}
        for i in range(30):
            o = 2 + i * 12
            aid = attrs[o]
            if aid == 0:
                continue
            flags = struct.unpack_from("<H", attrs, o + 1)[0]
            cur, worst = attrs[o + 3], attrs[o + 4]
            raw = int.from_bytes(attrs[o + 5:o + 11], "little")
            th = thresholds.get(aid, 0)
            row = {"id": aid, "name": ATA_NAMES.get(aid, f"廠商自訂 #{aid}"), "current": cur, "worst": worst,
                   "threshold": th, "raw": raw, "raw_hex": f"{raw:012X}", "prefail": bool(flags & 1)}
            table.append(row)
            by_id[aid] = row

        level, reasons = "good", []
        for r in table:
            if r["threshold"] and r["current"] <= r["threshold"] and r["current"] != 0:
                level = "bad"
                reasons.append(f"{r['name']} 低於門檻")
        for aid in (5, 197, 198):
            r = by_id.get(aid)
            if r and (r["raw"] & 0xFFFFFFFF) > 0:
                level = _worse(level, "caution")
                reasons.append(f"{r['name']} = {r['raw'] & 0xFFFFFFFF}")

        life = None
        if d.is_ssd:
            for aid in ATA_LIFE_ATTRS:
                r = by_id.get(aid)
                if r and 0 < r["current"] <= 100:
                    life = r["current"]
                    break
        temp = None
        for aid in (194, 190):
            r = by_id.get(aid)
            if r:
                t = r["raw"] & 0xFF
                if 0 < t < 120:
                    temp = t
                    break
        poh = (by_id[9]["raw"] & 0xFFFFFFFF) if 9 in by_id else None
        cycles = (by_id[12]["raw"] & 0xFFFFFFFF) if 12 in by_id else None
        unsafe = (by_id[174]["raw"] & 0xFFFFFFFF) if 174 in by_id else (by_id[192]["raw"] & 0xFFFFFFFF if 192 in by_id else None)
        written = None
        if 241 in by_id:
            written = (by_id[241]["raw"] & 0xFFFFFFFFFFFF) * 512   # 多數廠商以 LBA(512B) 計；部分以 32MB/GB 為單位
        if life is not None and life <= 10:
            level = _worse(level, "caution" if life > 0 else "bad")
            reasons.append(f"剩餘壽命僅 {life}%")
        if temp is not None:
            out[f"smart/disk{d.n}/temp"] = temp
        if life is not None:
            out[f"smart/disk{d.n}/life"] = life
        if poh is not None:
            out[f"smart/disk{d.n}/poh"] = poh
        if written is not None:
            out[f"smart/disk{d.n}/written"] = written
        d.detail = {
            "smart_ok": True, "protocol": "ATA", "health": level, "reasons": reasons, "life": life,
            "used": (100 - life) if life is not None else None,
            "temp": temp, "poh": poh, "power_cycles": cycles, "unsafe_shutdowns": unsafe, "written": written,
            "attributes": table,
            "warn_temp": temp_prop.get("warn") if temp_prop else None,
            "crit_temp": temp_prop.get("crit") if temp_prop else None,
        }

    @staticmethod
    def _ata_cmd(h, feature: int) -> bytes | None:
        # SENDCMDINPARAMS（pack 1）：cBufferSize, IDEREGS(8), bDriveNumber, bReserved[3], dwReserved[4], bBuffer[1]
        inbuf = struct.pack("<I8BB3x4I", 512, feature, 1, 1, 0x4F, 0xC2, 0xA0, 0xB0, 0, 0, 0, 0, 0, 0) + b"\0"
        raw = ioctl(h, SMART_RCV_DRIVE_DATA, inbuf, 16 + 512)
        if not raw or len(raw) < 16 + 362:
            return None
        return raw[16:16 + 512]

    # ------------------------------------------------------------ 取樣
    def poll(self, out: dict[str, float]) -> None:
        self._scan()
        for d in self.disks:
            if d.hw not in self.reg.hardware:
                continue                            # 系統來源已確認拔除，等它重新出現
            try:
                if d.protocol == "NVMe":
                    self._read_nvme(d, out)
                elif d.protocol == "ATA":
                    self._read_ata(d, out)
                else:
                    h = open_device(d.path)
                    tp = None
                    if h:
                        try:
                            tp = self._temp_property(h)
                        finally:
                            close_handle(h)
                    if tp and tp["temps"]:
                        out[f"smart/disk{d.n}/temp"] = tp["temps"][0]
                    d.detail = {"smart_ok": False, "protocol": d.protocol, "health": "unknown",
                                "note": f"{d.bus} 介面磁碟無法直接讀取 SMART（例如 USB 外接盒或 RAID）"}
            except Exception as e:  # noqa: BLE001
                log.exception("SMART read failed for disk %s", d.n)
                d.detail = {"smart_ok": False, "health": "unknown", "note": f"讀取失敗：{e}"}
        self._update_estimates()
        self._update_status()
        self.reg.extra["disks"] = self.export()

    # ------------------------------------------------------------ 壽命推估
    def _update_estimates(self) -> None:
        now = time.time()
        changed = False
        for d in self.disks:
            det = d.detail
            if not det.get("smart_ok") or not d.serial:
                continue
            key = f"{d.model}|{d.serial}"
            if key not in self.hist and d.old_key in self.hist and [x.old_key for x in self.disks].count(d.old_key) == 1:
                self.hist[key] = self.hist.pop(d.old_key)   # 舊索引的記錄搬到正確的名稱（多顆磁碟共用時無法分辨，不搬）
                changed = True
            rec = self.hist.setdefault(key, {"samples": []})
            snap = {"t": now, "poh": det.get("poh"), "used": det.get("used"), "written": det.get("written")}
            samples = rec["samples"]
            if not samples or now - samples[-1]["t"] >= 6 * 3600:
                samples.append(snap)
                del samples[:-400]
                changed = True
            det["estimate"] = self._estimate(det, samples, now)
        if changed:
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
                self.hist_path.write_text(json.dumps(self.hist, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                pass

    def _estimate(self, det: dict, samples: list, now: float) -> dict:
        est: dict = {}
        used, poh, written = det.get("used"), det.get("poh"), det.get("written")
        daily_hours = float(self.settings.get("daily_hours", 8))
        est["assumed_daily_hours"] = daily_hours
        # 以本工具長期記錄觀察實際每日通電時數與寫入量
        first = samples[0] if samples else None
        if first and now - first["t"] >= 86400 and poh is not None and first.get("poh") is not None:
            days = (now - first["t"]) / 86400
            dpoh = poh - first["poh"]
            if dpoh >= 0:
                est["observed_days"] = round(days, 1)
                est["observed_daily_hours"] = round(min(24.0, dpoh / days), 2)
            if written is not None and first.get("written") is not None:
                est["observed_daily_written"] = max(0, (written - first["written"]) / days)
        hours_per_day = est.get("observed_daily_hours") or daily_hours
        if used is None:
            est["method"] = "none"
            return est
        if used >= 1 and poh:
            rate = used / poh                                   # 每通電小時消耗 %
            remain_poh = (100 - used) / rate
            est["method"] = "wear"
            est["wear_per_1000h"] = round(rate * 1000, 3)
            est["remaining_poh"] = round(remain_poh)
            est["remaining_years"] = round(remain_poh / max(0.5, hours_per_day) / 365, 1)
            if written:
                tbw = written / used * 100
                est["estimated_tbw"] = tbw
                est["remaining_tbw"] = max(0, tbw - written)
                dw = est.get("observed_daily_written")
                if dw:
                    est["remaining_years_by_writes"] = round(est["remaining_tbw"] / dw / 365, 1) if dw > 0 else None
        else:
            est["method"] = "too_new"
        return est

    def export(self) -> list[dict]:
        res = []
        space = self.reg.extra.get("disk_space", {})   # 由系統資訊來源定期更新的磁碟區容量
        for d in self.disks:
            res.append({
                "n": d.n, "hw": d.hw, "model": d.model, "serial": d.serial, "firmware": d.firmware,
                "bus": d.bus, "protocol": d.protocol, "ssd": d.is_ssd, "size": d.size,
                "space": space.get(d.hw), **d.detail,
            })
        return res


def _worse(a: str, b: str) -> str:
    order = {"good": 0, "unknown": 0, "caution": 1, "bad": 2}
    return a if order.get(a, 0) >= order.get(b, 0) else b


def _gb(n: int) -> str:
    if not n:
        return "—"
    return f"{n / 1e9:,.0f} GB" if n < 1e12 else f"{n / 1e12:.2f} TB"


def _tb(n: int) -> str:
    if n >= 1e12:
        return f"{n / 1e12:.2f} TB"
    return f"{n / 1e9:.1f} GB"
