"""感測器登錄、環形歷史緩衝、統計（最小／最大／平均）與取樣迴圈。"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from array import array
from dataclasses import asdict, dataclass, field

log = logging.getLogger("monitor")
NaN = float("nan")


def is_temp_margin(name: str) -> bool:
    """「Distance to TjMax」之類的讀數是距離降頻溫度的差值，單位雖是 °C 但不是溫度。"""
    n = name.lower()
    return "tjmax" in n or "tj max" in n or "distance to" in n


@dataclass
class Hardware:
    id: str
    type: str            # cpu / memory / gpu / disk / network / motherboard / fan / other
    name: str
    source: str
    order: int = 100
    info: dict = field(default_factory=dict)   # 靜態資訊（顯示用）


@dataclass
class Sensor:
    id: str
    hw: str
    name: str
    kind: str            # usage / temperature / fan / clock / power / voltage / current / throughput / data / memory / level / count / time / other
    unit: str
    source: str
    role: str | None = None   # 效能頁使用的角色，例如 usage、temp、read、write
    decimals: int = 1
    idx: int = -1


class Registry:
    """所有硬體與感測器、歷史資料、統計。執行緒安全。"""

    def __init__(self, capacity: int) -> None:
        self.lock = threading.RLock()
        self.capacity = capacity
        self.hardware: dict[str, Hardware] = {}
        self.sensors: dict[str, Sensor] = {}
        self.order: list[str] = []
        self.meta_version = 0
        self.seq = -1                      # 最新一筆取樣序號
        self.ts = array("d", [NaN]) * capacity
        self.values: dict[str, array] = {}
        self.current: dict[str, float] = {}
        self.stat_min: dict[str, float] = {}
        self.stat_max: dict[str, float] = {}
        self.stat_sum: dict[str, float] = {}
        self.stat_cnt: dict[str, int] = {}
        self.stats_since = time.time()
        self.aliases: dict[str, str] = {}
        self.extra: dict[str, object] = {}   # 其他提供給前端的資料（例如磁碟 SMART 詳情）

    # ---- 登錄
    def add_hardware(self, hw: Hardware) -> Hardware:
        with self.lock:
            old = self.hardware.get(hw.id)
            if old is None:
                self.hardware[hw.id] = hw
                self.meta_version += 1
                return hw
            if old.name != hw.name or old.info != hw.info:
                old.name = hw.name
                old.info = hw.info
                self.meta_version += 1
            return old

    def update_info(self, hw_id: str, info: dict) -> None:
        with self.lock:
            hw = self.hardware.get(hw_id)
            if hw is not None:
                merged = {**hw.info, **info}
                if merged != hw.info:
                    hw.info = merged
                    self.meta_version += 1

    def remove_hardware(self, hw_id: str) -> bool:
        """移除硬體與它的所有感測器、歷史與統計（例如拔掉的外接硬碟）。

        以新的 dict 取代而不是就地刪除：其他執行緒可能正在沒有鎖的情況下逐一讀取（例如風扇控制）。
        """
        with self.lock:
            if hw_id not in self.hardware:
                return False
            self.hardware = {k: v for k, v in self.hardware.items() if k != hw_id}
            gone = {sid for sid, s in self.sensors.items() if s.hw == hw_id}
            self.sensors = {k: v for k, v in self.sensors.items() if k not in gone}
            self.order = [sid for sid in self.order if sid not in gone]
            for i, sid in enumerate(self.order):
                self.sensors[sid].idx = i
            for d in (self.values, self.current, self.stat_min, self.stat_max, self.stat_sum, self.stat_cnt):
                for sid in gone:
                    d.pop(sid, None)
            self.meta_version += 1
            return True

    def add_sensor(self, s: Sensor) -> Sensor:
        with self.lock:
            old = self.sensors.get(s.id)
            if old is not None:
                if old.name != s.name:
                    old.name = s.name
                    self.meta_version += 1
                return old
            s.idx = len(self.order)
            self.sensors[s.id] = s
            self.order.append(s.id)
            self.values[s.id] = array("d", [NaN]) * self.capacity
            self.meta_version += 1
            return s

    # ---- 取樣
    def push(self, t: float, vals: dict[str, float]) -> None:
        with self.lock:
            self.seq += 1
            pos = self.seq % self.capacity
            self.ts[pos] = t
            for sid, arr in self.values.items():
                v = vals.get(sid)
                if v is None or not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v):
                    arr[pos] = NaN
                    self.current.pop(sid, None)
                    continue
                v = float(v)
                arr[pos] = v
                self.current[sid] = v
                if sid in self.stat_cnt:
                    if v < self.stat_min[sid]:
                        self.stat_min[sid] = v
                    if v > self.stat_max[sid]:
                        self.stat_max[sid] = v
                    self.stat_sum[sid] += v
                    self.stat_cnt[sid] += 1
                else:
                    self.stat_min[sid] = self.stat_max[sid] = self.stat_sum[sid] = v
                    self.stat_cnt[sid] = 1

    def reset_stats(self) -> None:
        with self.lock:
            self.stat_min.clear()
            self.stat_max.clear()
            self.stat_sum.clear()
            self.stat_cnt.clear()
            self.stats_since = time.time()

    # ---- 輸出
    def meta(self) -> dict:
        with self.lock:
            return {
                "version": self.meta_version,
                "hardware": [asdict(h) for h in sorted(self.hardware.values(), key=lambda h: (h.order, h.id))],
                "sensors": [asdict(self.sensors[sid]) for sid in self.order],
                "aliases": dict(self.aliases),
            }

    def data(self, since: int, window: int) -> dict:
        """回傳序號大於 since 的取樣（最多 window 筆）。"""
        with self.lock:
            latest = self.seq
            first = max(since + 1, latest - min(window, self.capacity) + 1, 0)
            seqs = range(first, latest + 1)
            pos = [s % self.capacity for s in seqs]
            ts = [round(self.ts[p], 3) for p in pos]
            series = {}
            for sid in self.order:
                arr = self.values[sid]
                col = [_r(arr[p]) for p in pos]
                if any(c is not None for c in col):
                    series[sid] = col
            stats = {}
            for sid, cnt in self.stat_cnt.items():
                stats[sid] = [_r(self.stat_min[sid]), _r(self.stat_max[sid]), _r(self.stat_sum[sid] / cnt)]
            return {
                "from": first, "to": latest, "t": ts, "v": series, "stats": stats,
                "stats_since": self.stats_since, "meta_version": self.meta_version,
            }

    def history_rows(self, window: int):
        with self.lock:
            latest = self.seq
            first = max(latest - min(window, self.capacity) + 1, 0)
            ids = list(self.order)
            rows = []
            for s in range(first, latest + 1):
                p = s % self.capacity
                rows.append([self.ts[p]] + [self.values[i][p] for i in ids])
            return [self.sensors[i] for i in ids], [self.hardware.get(self.sensors[i].hw) for i in ids], rows


def _r(v: float):
    if v is None or math.isnan(v):
        return None
    a = abs(v)
    if a >= 1000:
        return round(v, 1)
    if a >= 10:
        return round(v, 2)
    return round(v, 3)


class Provider:
    key = "base"
    title = "基底"
    description = ""
    poll_every = 1          # 每幾個取樣週期執行一次 poll

    def __init__(self, reg: Registry, settings: dict) -> None:
        self.reg = reg
        self.settings = settings
        self.ok = False
        self.status = "未啟動"
        self.detail = ""
        self.errors = 0
        self.last: dict[str, float] = {}

    def start(self) -> None:  # 偵測硬體並登錄感測器
        pass

    def poll(self, out: dict[str, float]) -> None:
        pass

    def stop(self) -> None:
        pass

    def describe(self) -> dict:
        return {"key": self.key, "title": self.title, "description": self.description,
                "ok": self.ok, "status": self.status, "detail": self.detail}


class Collector(threading.Thread):
    def __init__(self, reg: Registry, providers: list[Provider], interval: float) -> None:
        super().__init__(daemon=True, name="collector")
        self.reg = reg
        self.providers = providers
        self.interval = interval
        self.stop_event = threading.Event()
        self.tick = 0
        self.ready = threading.Event()
        self.after_push: list = []   # 每次取樣寫入後執行（例如風扇控制），在取樣執行緒中依序呼叫

    def run(self) -> None:
        for p in self.providers:
            try:
                p.start()
            except Exception as e:  # noqa: BLE001
                p.ok = False
                p.status = "錯誤"
                p.detail = f"{type(e).__name__}: {e}"
                log.exception("provider %s start failed", p.key)
        resolve_aliases(self.reg)
        self.ready.set()
        next_t = time.time()
        while not self.stop_event.is_set():
            t0 = time.time()
            vals: dict[str, float] = {}
            for p in self.providers:
                if not p.ok:
                    continue
                if self.tick % max(1, p.poll_every) == 0:
                    try:
                        fresh: dict[str, float] = {}
                        p.poll(fresh)
                        p.last = fresh
                    except Exception as e:  # noqa: BLE001
                        p.errors += 1
                        p.detail = f"讀取錯誤：{type(e).__name__}: {e}"
                        log.exception("provider %s poll failed", p.key)
                        if p.errors > 30:
                            p.ok = False
                            p.status = "已停用（錯誤過多）"
                vals.update(p.last)
            mv = self.reg.meta_version
            self.reg.push(t0, vals)
            if mv != getattr(self, "_alias_mv", None):
                resolve_aliases(self.reg)
                self._alias_mv = self.reg.meta_version
            for hook in self.after_push:
                try:
                    hook()
                except Exception:  # noqa: BLE001
                    log.exception("after-push hook failed")
            self.tick += 1
            next_t += self.interval
            delay = next_t - time.time()
            if delay < -self.interval:
                next_t = time.time()
                delay = 0
            self.stop_event.wait(max(0.0, delay))
        for p in self.providers:
            try:
                p.stop()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- 主要感測器對應（效能頁用）

_CPU_TEMP_RULES = [
    ("lhm", r"^cpu package$|^core \(tctl/tdie\)$|^cpu \(tctl/tdie\)$"),
    ("hwinfo", r"^cpu package$|^cpu \(tctl/tdie\)$|^cpu \(tctl\)$"),
    ("lhm", r"^core max$|^core average$"),
    ("hwinfo", r"^core max$|^cpu$"),
]
_CPU_POWER_RULES = [
    ("lhm", r"^cpu package$|^package$"),
    ("hwinfo", r"^cpu package power$"),
]


def _find(reg: Registry, kind: str, rules, hw_filter=None) -> str | None:
    for source, pat in rules:
        rx = re.compile(pat, re.I)
        for sid in reg.order:
            s = reg.sensors[sid]
            if s.kind != kind or s.source != source:
                continue
            hw = reg.hardware.get(s.hw)
            if hw_filter and hw is not None and not hw_filter(hw):
                continue
            if rx.search(s.name.strip()):
                return sid
    return None


def resolve_aliases(reg: Registry) -> None:
    with reg.lock:
        al: dict[str, str] = {}
        cpu_hw = lambda h: h.type == "cpu"  # noqa: E731
        t = _find(reg, "temperature", _CPU_TEMP_RULES, cpu_hw)
        if t is None:
            # 其次：HP 商用電腦 BIOS 回報的 CPU 溫度（Thermal Index，可能有幾度誤差）
            for sid in reg.order:
                s = reg.sensors[sid]
                if s.kind == "temperature" and s.source == "hpwmi" and re.search(r"\bcpu\b", s.name, re.I):
                    t = sid
                    break
        if t is None:
            # 退而求其次：ACPI 熱區
            for sid in reg.order:
                s = reg.sensors[sid]
                if s.kind == "temperature" and s.source == "acpi":
                    t = sid
                    break
        if t:
            al["cpu.temp"] = t
        p = _find(reg, "power", _CPU_POWER_RULES, cpu_hw)
        if p:
            al["cpu.power"] = p
        # 角色直接對應（provider 已設定 role 的感測器）
        for sid in reg.order:
            s = reg.sensors[sid]
            if s.role:
                al.setdefault(f"{s.hw}.{s.role}", sid)
        reg.aliases = al
        reg.meta_version += 1 if al != getattr(reg, "_prev_alias", None) else 0
        reg._prev_alias = al  # type: ignore[attr-defined]
