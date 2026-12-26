"""風扇轉速控制：依溫度曲線或固定轉速，透過 LibreHardwareMonitor 設定主機板與顯示卡風扇。

不寫死任何硬體：啟動後從 LHM 找出「可控制」的風扇通道（有 IControl 的 Control 感測器），
這台電腦有幾個就顯示幾個；筆電、品牌電腦等不支援的裝置只會顯示「沒有可控制的風扇」。

安全原則
- 每個風扇預設「自動」（交給 BIOS／顯示卡驅動），沒有設定過就不會寫入任何值。
- 最低轉速底線：硬體下限與 FLOOR_* 取較大者，曲線或固定值再低也不會低於底線；
  溫度曲線模式另有 CURVE_MIN（40%）下限，所有風扇一律套用。
- 溫度曲線可參考多個溫度來源，取其中最高溫；任何一個來源讀不到時改為全速；CPU 或顯示卡達 EMERGENCY_TEMP 時，所有自訂控制的風扇全速。
- 寫入後讀回實際輸出，對不上（例如睡眠喚醒後被 BIOS 改回、主機板不支援這個接頭）會重新寫入並在介面提示。
- 結束程式（「結束程式」按鈕、關閉命令視窗、重新啟動、換新版）時把風扇交還自動控制。
  程式被強制結束或當掉時無法還原，風扇會停在最後設定的轉速，直到重新開機或重新啟動本程式。
"""
from __future__ import annotations

import atexit
import ctypes
import logging
import math
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger("monitor")

MODES = ("auto", "fixed", "curve")
FLOOR_DEFAULT = 20.0        # 主機板一般風扇接頭的最低轉速（%）
FLOOR_CRITICAL = 30.0       # CPU 風扇、水冷幫浦接頭的最低轉速（%）
EMERGENCY_TEMP = 90.0       # CPU 或顯示卡達到這個溫度：所有自訂控制的風扇全速
EMERGENCY_CLEAR = 85.0      # 降到這個溫度以下才解除緊急全速
MISSING_TICKS = 5           # 連續幾次讀不到溫度來源就改為全速
STEP_UP = 10.0              # 升速：每秒最多 +10%（避免轉速突然暴衝）
STEP_DOWN = 3.0             # 降速：每秒最多 -3%（慢慢降，避免忽快忽慢）
HYSTERESIS = 3.0            # 降速需要溫度比曲線低 3 °C 以上，避免在臨界溫度附近反覆升降
MISMATCH_TOLERANCE = 3.0    # 讀回的實際輸出與寫入值相差超過這麼多（%）視為沒有生效
TEMP_MIN, TEMP_MAX = 0.0, 120.0
MAX_POINTS = 8
MAX_SOURCES = 8             # 每個風扇最多參考幾個溫度來源（取其中最高溫）
CURVE_MIN = 40.0            # 溫度曲線模式的最低轉速（%），所有風扇一律套用（固定轉速模式不受影響）；
                            # 實測 RTX 3060 的風扇低於 40% 無法從停止穩定起轉，曲線再低也只是停轉

DEFAULT_CURVE_CPU = [[40, 40], [55, 50], [65, 60], [75, 80], [85, 100]]
DEFAULT_CURVE_GPU = [[45, 40], [60, 50], [70, 65], [78, 85], [83, 100]]


def interp(points: list[list[float]], t: float) -> float:
    """溫度 → 轉速（%）：點與點之間線性內插，超出範圍時取最前／最後一點的轉速。"""
    if t <= points[0][0]:
        return float(points[0][1])
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if t <= t1:
            return float(p0 + (p1 - p0) * (t - t0) / (t1 - t0)) if t1 > t0 else float(p1)
    return float(points[-1][1])


def clean_points(raw) -> list[list[float]] | None:
    """驗證曲線：2～8 個 [溫度, 轉速] 點，依溫度排序，溫度不可重複。"""
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_POINTS:
        return None
    pts = []
    for p in raw:
        try:
            t, v = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            return None
        if not (math.isfinite(t) and math.isfinite(v)):
            return None
        pts.append([round(min(TEMP_MAX, max(TEMP_MIN, t)), 1), round(min(100.0, max(0.0, v)), 1)])
    pts.sort(key=lambda p: p[0])
    if any(b[0] - a[0] < 1 for a, b in zip(pts, pts[1:])):
        return None
    return pts


@dataclass
class Channel:
    id: str                 # 控制感測器 id（例如 lhm/lpc/nct6687d/0/control/0）
    hw: str                 # 所屬硬體 id
    name: str
    kind: str               # motherboard / gpu
    ctl: object             # LHM IControl
    fan_id: str | None      # 對應的轉速感測器 id
    hw_min: float
    hw_max: float
    floor: float
    pump: bool = False
    out: float | None = None        # 目前的命令值（%）；None＝沒有在控制
    written: int | None = None      # 上一次實際寫入的值
    software: bool = False          # 目前是否由本程式控制（寫入過、還沒交還自動）
    missing: int = 0
    mismatch: int = 0
    unsupported: bool = False
    nudge: bool = False             # 重新寫入相同值時交替加極小值（LHM 遇到相同值不會再寫入硬體）
    temp: float | None = None       # 曲線使用的溫度（多個來源時為其中最高者）
    temp_src: str | None = None     # 提供這個溫度的來源
    status: str = "自動"
    level: str = "ok"               # ok / warn / bad
    extra: dict = field(default_factory=dict)


class FanController:
    def __init__(self, reg, settings: dict, lhm, save) -> None:
        self.reg = reg
        self.settings = settings
        self.lhm = lhm                  # LHMProvider：提供 map（感測器 id → LHM ISensor）
        self.save = save
        self.lock = threading.RLock()
        self.channels: dict[str, Channel] = {}
        self.discovered = False
        self.closed = False
        self.emergency = False
        self.emergency_src: list[str] = []
        self._last_tick = None
        self._console_handler = None
        atexit.register(self.release_all)
        self._install_console_handler()

    # ---------------------------------------------------------------- 設定
    def _cfg_all(self) -> dict:
        fc = self.settings.get("fan_control")
        if not isinstance(fc, dict):
            fc = {}
            self.settings["fan_control"] = fc
        return fc

    def _cfg(self, ch: Channel) -> dict:
        c = self._cfg_all().get(ch.id)
        return c if isinstance(c, dict) else {}

    def _default_source(self, ch: Channel) -> str | None:
        al = self.reg.aliases
        if ch.kind == "gpu":
            temps = [s for s in self.reg.sensors.values() if s.kind == "temperature" and s.hw == ch.hw]
            core = next((s.id for s in temps if s.name.lower() in ("gpu core", "gpu")), None)
            return core or (temps[0].id if temps else None) or next(
                (v for k, v in al.items() if k.startswith("gpu") and k.endswith(".temp")), None)
        return al.get("cpu.temp")

    @staticmethod
    def _curve_floor(ch: Channel) -> float:
        """溫度曲線模式的最低轉速：CURVE_MIN 與這個風扇的安全底線取較大者。"""
        return min(ch.hw_max, max(ch.floor, CURVE_MIN))

    def _lift(self, ch: Channel, pts: list[list[float]]) -> list[list[float]]:
        """把曲線上低於最低轉速的點提高到最低轉速（舊版存的曲線也一樣處理）。"""
        cf = self._curve_floor(ch)
        return [[t, max(cf, p)] for t, p in pts]

    def _default_points(self, ch: Channel) -> list[list[float]]:
        return self._lift(ch, [list(p) for p in (DEFAULT_CURVE_GPU if ch.kind == "gpu" else DEFAULT_CURVE_CPU)])

    def _effective(self, ch: Channel) -> dict:
        c = self._cfg(ch)
        mode = c.get("mode") if c.get("mode") in MODES else "auto"
        pts = self._lift(ch, clean_points(c.get("points")) or self._default_points(ch))
        # 溫度來源：sources（清單，取最高溫）；1.9.0 存的是單一的 source
        raw = c.get("sources")
        if not isinstance(raw, list):
            raw = [c.get("source")]
        src = self._clean_sources(raw)
        if not src:
            d = self._default_source(ch)
            src = [d] if d else []
        try:
            fixed = float(c.get("fixed", 60))
        except (TypeError, ValueError):
            fixed = 60.0
        return {"mode": mode, "points": pts, "sources": src, "fixed": min(100.0, max(ch.floor, fixed))}

    def _clean_sources(self, raw) -> list[str]:
        """只留下存在的溫度感測器，去除重複，最多 MAX_SOURCES 個（不存在的來源例如拔掉的磁碟直接略過）。"""
        out: list[str] = []
        for sid in raw if isinstance(raw, list) else []:
            s = self.reg.sensors.get(sid) if isinstance(sid, str) else None
            if s is not None and s.kind == "temperature" and sid not in out:
                out.append(sid)
        return out[:MAX_SOURCES]

    def _src_label(self, sid: str | None) -> str:
        """來源的顯示名稱；名稱重複時（例如每顆磁碟都叫「磁碟溫度」）加上硬體名稱。"""
        s = self.reg.sensors.get(sid) if sid else None
        if s is None:
            return ""
        dup = sum(1 for o in self.reg.sensors.values() if o.kind == "temperature" and o.name == s.name) > 1
        return f"{s.name}（{self._hw_name(s.hw)}）" if dup else s.name

    # ---------------------------------------------------------------- 偵測
    def _discover(self) -> None:
        lhm = self.lhm
        if not getattr(lhm, "ok", False) or not hasattr(lhm, "map"):
            return
        found: dict[str, Channel] = {}
        for sid, s in list(lhm.map.items()):
            try:
                if str(s.SensorType) != "Control" or s.Control is None:
                    continue
                ctl = s.Control
                meta = self.reg.sensors.get(sid)
                hw = self.reg.hardware.get(meta.hw) if meta else None
                kind = "gpu" if hw is not None and hw.type == "gpu" else "motherboard"
                name = str(s.Name)
                low = name.lower()
                hw_min = float(ctl.MinSoftwareValue)
                hw_max = float(ctl.MaxSoftwareValue) or 100.0
                rule = FLOOR_CRITICAL if ("cpu" in low or "pump" in low) else FLOOR_DEFAULT
                floor = hw_min if kind == "gpu" else max(hw_min, rule)
                fan_id = sid.replace("/control/", "/fan/")
                found[sid] = Channel(
                    id=sid, hw=meta.hw if meta else "", name=name, kind=kind, ctl=ctl,
                    fan_id=fan_id if fan_id in self.reg.sensors else None,
                    hw_min=hw_min, hw_max=min(100.0, hw_max), floor=min(floor, hw_max), pump="pump" in low)
            except Exception:  # noqa: BLE001
                log.exception("fan control: inspect %s failed", sid)
        # 緊急全速的溫度來源：CPU 溫度與所有顯示卡核心溫度
        src = []
        if self.reg.aliases.get("cpu.temp"):
            src.append(self.reg.aliases["cpu.temp"])
        for s in self.reg.sensors.values():
            hw = self.reg.hardware.get(s.hw)
            if s.kind == "temperature" and hw is not None and hw.type == "gpu" and (
                    s.role == "temp" or s.name.lower() in ("gpu core", "gpu")):
                src.append(s.id)
        with self.lock:
            self.channels = found
            self.emergency_src = src
            self.discovered = True
        log.info("fan control: %d controllable channel(s): %s", len(found),
                 ", ".join(f"{c.name}({c.kind}, floor {c.floor:.0f}%)" for c in found.values()))

    # ---------------------------------------------------------------- 取樣後執行（取樣執行緒）
    def tick(self) -> None:
        if self.closed:
            return
        if not self.discovered:
            if self.reg.seq < 2:       # 先讓 LHM 讀一兩次，讀回值才有意義
                return
            self._discover()
            if not self.discovered:
                return
        now = time.monotonic()
        dt = 1.0 if self._last_tick is None else min(10.0, max(0.2, now - self._last_tick))
        self._last_tick = now
        with self.reg.lock:
            cur = dict(self.reg.current)
        temps = [cur[s] for s in self.emergency_src if s in cur]
        if self.emergency:
            if not temps or max(temps) < EMERGENCY_CLEAR:
                self.emergency = False
                log.info("fan control: emergency cleared")
        elif temps and max(temps) >= EMERGENCY_TEMP:
            self.emergency = True
            log.warning("fan control: emergency full speed (%.0f °C)", max(temps))
        with self.lock:
            if self.closed:
                return
            for ch in self.channels.values():
                try:
                    self._step(ch, cur, dt)
                except Exception as e:  # noqa: BLE001
                    ch.status, ch.level = f"控制失敗：{type(e).__name__}", "bad"
                    log.exception("fan control: %s failed", ch.name)

    def _step(self, ch: Channel, cur: dict, dt: float) -> None:
        cfg = self._effective(ch)
        mode = cfg["mode"]
        srcs = cfg["sources"]
        vals = [(cur[s], s) for s in srcs if s in cur]
        ch.temp, ch.temp_src = max(vals) if vals else (None, None)   # 多個來源取最高溫
        lost = not srcs or len(vals) < len(srcs)                     # 有任何一個來源讀不到
        if mode == "auto":
            if ch.software:
                self._release(ch)
            ch.out, ch.missing, ch.mismatch, ch.unsupported = None, 0, 0, False
            ch.status, ch.level = ("自動（顯示卡驅動控制）" if ch.kind == "gpu" else "自動（BIOS 控制）"), "ok"
            return
        level, status = "ok", ""
        if mode == "fixed":
            target = cfg["fixed"]
            status = f"固定 {target:.0f}%"
        else:
            t = ch.temp
            # 任何一個來源連續讀不到就全速（讀不到的那個可能正是最熱的）；短暫缺值時先用其餘來源的最高溫
            ch.missing = ch.missing + 1 if lost else 0
            if ch.missing >= MISSING_TICKS:
                miss = len(srcs) - len(vals)
                what = "讀不到溫度來源" if not vals else f"有 {miss} 個溫度來源讀不到"
                target, status, level = 100.0, f"{what}，已改為全速", "bad"
            elif t is None:
                target, status = (ch.out if ch.out is not None else 100.0), "等待溫度讀數…"
            else:
                up = interp(cfg["points"], t)
                down = interp(cfg["points"], t + HYSTERESIS)
                if ch.out is None:
                    target = up
                elif up > ch.out:
                    target = min(up, ch.out + STEP_UP * dt)
                elif down < ch.out:
                    target = max(down, ch.out - STEP_DOWN * dt)
                else:
                    target = ch.out
                who = f"{self._src_label(ch.temp_src)} " if len(srcs) > 1 else ""
                status = f"溫度曲線：{who}{t:.0f} °C → {max(self._curve_floor(ch), min(ch.hw_max, up)):.0f}%"
        if self.emergency:
            target, status, level = 100.0, f"CPU／顯示卡達 {EMERGENCY_TEMP:.0f} °C，緊急全速", "bad"
        floor = self._curve_floor(ch) if mode == "curve" else ch.floor   # 溫度曲線另有 CURVE_MIN 下限
        value = min(ch.hw_max, max(floor, target))
        ch.out = value
        self._write(ch, value, cur.get(ch.id))
        if ch.unsupported:
            status, level = "寫入沒有生效：這個接頭可能不支援軟體控制，建議改回「自動」", "warn"
        ch.status, ch.level = status, level

    def _write(self, ch: Channel, value: float, actual: float | None) -> None:
        v = int(round(value))
        # 讀回的實際輸出（上一次寫入的結果）與寫入值不符：重新寫入；持續不符就標示「不支援」
        if ch.software and ch.written is not None and actual is not None:
            if abs(actual - ch.written) > MISMATCH_TOLERANCE:
                ch.mismatch += 1
            else:
                ch.mismatch = 0
                ch.unsupported = False
        if ch.mismatch >= 10 and not ch.unsupported:
            ch.unsupported = True
            log.warning("fan control: %s does not follow software control (read back %s, wrote %s)",
                        ch.name, actual, ch.written)
        # 不符時每 3 次重新寫入一次；已判定不支援後改為每 30 次（例如睡眠喚醒後才恢復的情況）
        every = 30 if ch.unsupported else 3
        force = ch.mismatch > 0 and ch.mismatch % every == 0
        if ch.software and v == ch.written and not force:
            return
        val = float(v)
        if force:
            ch.nudge = not ch.nudge
            val += 0.001 if ch.nudge else 0.0   # 換一個極小的差值，讓 LHM 把相同的轉速再寫一次
            if not ch.unsupported:
                log.info("fan control: re-apply %s %d%% (read back %s)", ch.name, v, actual)
        if not ch.software:
            log.info("fan control: take over %s at %d%%", ch.name, v)
        ch.ctl.SetSoftware(val)
        ch.software = True
        ch.written = v

    def _release(self, ch: Channel) -> None:
        try:
            ch.ctl.SetDefault()
            log.info("fan control: released %s to default", ch.name)
        except Exception:  # noqa: BLE001
            log.exception("fan control: release %s failed", ch.name)
        ch.software = False
        ch.written = None
        ch.out = None

    def release_all(self) -> None:
        """把所有由本程式控制的風扇交還 BIOS／驅動（結束程式時呼叫；可重複呼叫）。"""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            for ch in self.channels.values():
                if ch.software:
                    self._release(ch)

    def _install_console_handler(self) -> None:
        """命令視窗被關閉、登出或關機時，先交還風扇控制（pythonw 沒有命令視窗時不會觸發）。"""
        try:
            handler_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

            def on_event(event: int) -> int:
                if event in (0, 1, 2, 5, 6):   # Ctrl+C、Ctrl+Break、關閉視窗、登出、關機
                    self.release_all()
                return 0                        # 交給下一個處理常式（Python 預設行為）

            self._console_handler = handler_type(on_event)
            ctypes.windll.kernel32.SetConsoleCtrlHandler(self._console_handler, 1)
        except Exception:  # noqa: BLE001
            log.exception("fan control: console handler failed")

    # ---------------------------------------------------------------- API
    def _hw_name(self, hw_id: str) -> str:
        hw = self.reg.hardware.get(hw_id)
        return hw.name if hw else hw_id

    def state(self) -> dict:
        lhm = self.lhm
        available, reason = True, ""
        if not getattr(lhm, "ok", False):
            available = False
            reason = f"需要 LibreHardwareMonitor（目前：{getattr(lhm, 'status', '未啟動')}）。{getattr(lhm, 'detail', '')}".strip()
        elif not self.discovered:
            available, reason = False, "正在偵測可控制的風扇…"
        elif not self.channels:
            available = False
            reason = "這台電腦沒有偵測到可由軟體控制的風扇。筆電與品牌電腦的風扇多由原廠韌體控制，只能用原廠軟體調整。"
        with self.reg.lock:
            cur = dict(self.reg.current)
            fan_max = {sid: self.reg.stat_max.get(sid) for sid in self.reg.sensors}
        chans = []
        with self.lock:
            for ch in self.channels.values():
                cfg = self._effective(ch)
                chans.append({
                    "id": ch.id, "name": ch.name, "kind": ch.kind, "hw": ch.hw, "hw_name": self._hw_name(ch.hw),
                    "fan_id": ch.fan_id, "pump": ch.pump, "floor": ch.floor, "max": ch.hw_max,
                    "curve_floor": self._curve_floor(ch),
                    "mode": cfg["mode"], "fixed": cfg["fixed"], "source_ids": cfg["sources"], "points": cfg["points"],
                    "temp_src": ch.temp_src,
                    "default_points": self._default_points(ch),
                    "out": None if ch.out is None else round(ch.out, 1),
                    "value": cur.get(ch.id), "rpm": cur.get(ch.fan_id) if ch.fan_id else None,
                    "spun": bool(ch.fan_id and (fan_max.get(ch.fan_id) or 0) > 0),
                    "temp": ch.temp, "status": ch.status, "level": ch.level, "software": ch.software,
                })
        sources = []
        for s in self.reg.sensors.values():
            if s.kind != "temperature" or s.source == "acpi":
                continue
            sources.append({"id": s.id, "name": s.name, "label": self._src_label(s.id), "hw_name": self._hw_name(s.hw),
                            "hw_type": getattr(self.reg.hardware.get(s.hw), "type", "other")})
        return {"available": available, "reason": reason, "emergency": self.emergency,
                "emergency_temp": EMERGENCY_TEMP, "curve_min": CURVE_MIN, "channels": chans, "sources": sources,
                "cpu_temp": self.reg.aliases.get("cpu.temp")}

    def configure(self, body: dict) -> dict:
        cid = str(body.get("id") or "")
        with self.lock:
            ch = self.channels.get(cid)
            if ch is None:
                return {"ok": False, "message": "找不到這個風扇"}
            cfg = dict(self._effective(ch))
            if "mode" in body:
                if body["mode"] not in MODES:
                    return {"ok": False, "message": "模式錯誤"}
                cfg["mode"] = body["mode"]
            if "fixed" in body:
                try:
                    cfg["fixed"] = round(min(100.0, max(ch.floor, float(body["fixed"]))))
                except (TypeError, ValueError):
                    return {"ok": False, "message": "轉速錯誤"}
            if "sources" in body or "source" in body:
                raw = body["sources"] if "sources" in body else [body["source"]]
                if (not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SOURCES
                        or any(not isinstance(x, str) for x in raw)):
                    return {"ok": False, "message": f"溫度來源需要 1～{MAX_SOURCES} 個"}
                src = self._clean_sources(raw)
                if len(src) != len(set(raw)):
                    return {"ok": False, "message": "溫度來源錯誤（找不到感測器或不是溫度）"}
                cfg["sources"] = src
            if "points" in body:
                pts = clean_points(body["points"])
                if pts is None:
                    return {"ok": False, "message": "曲線格式錯誤（需要 2～8 個點，溫度相差至少 1 °C）"}
                cfg["points"] = self._lift(ch, pts)
            self._cfg_all()[ch.id] = {"mode": cfg["mode"], "fixed": cfg["fixed"], "sources": cfg["sources"],
                                      "points": cfg["points"]}
            ch.mismatch, ch.unsupported, ch.missing = 0, False, 0
            log.info("fan control: %s -> %s", ch.name, self._cfg_all()[ch.id])
        self.save()
        return {"ok": True, "state": self.state()}

    def reset_all(self) -> dict:
        with self.lock:
            for c in self._cfg_all().values():
                if isinstance(c, dict):
                    c["mode"] = "auto"
        self.save()
        log.info("fan control: all channels set to auto")
        return {"ok": True, "state": self.state()}
