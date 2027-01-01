"""程式進入點：啟動取樣、HTTP 伺服器並開啟瀏覽器視窗。"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import math
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import winreg
from pathlib import Path

from . import autostart, pawnio
from .core import Collector, Registry
from .fancontrol import FanController
from .providers.battery import BatteryProvider
from .providers.hpwmi import HPWmiProvider
from .providers.hwinfo import HWiNFOProvider
from .providers.lhm import LHMProvider
from .providers.nvidia import NvidiaProvider
from .providers.storage import StorageProvider
from .providers.system import SystemProvider
from .server import APP_ID, make_server
from .winapi import (LocationWatcher, find_windows_by_title, fine_timer, fit_in_work_area, force_topmost, frame_offsets,
                     is_admin, is_topmost, is_window, launch_unelevated, maximize_window, minimize_console, mouse_button_down,
                     move_window, set_window_alpha, set_window_pos, work_area,
                     rect_visible, relaunch_elevated, set_dpi_aware, set_topmost, topmost_diag, window_rect, window_scale,
                     window_state)

FROZEN = getattr(sys, "frozen", False)          # 由 PyInstaller 打包成 exe 時為 True
if FROZEN:
    BUNDLE = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))   # 唯讀：網頁、DLL
    ROOT = Path(sys.executable).resolve().parent                           # exe 所在資料夾
else:
    BUNDLE = ROOT = Path(__file__).resolve().parent.parent
WEB = BUNDLE / "web"
LIB_LHM = BUNDLE / "lib" / "lhm"
PAWNIO_SETUP = BUNDLE / "lib" / "pawnio" / "PawnIO_setup.exe"   # 隨程式打包的 PawnIO 官方安裝檔（tools/fetch_pawnio.py 下載）
VERSION = "1.10.8"


def _pick_data_dir() -> Path:
    """資料（設定、記錄、磁碟歷史）優先放在程式旁的 data 資料夾；不可寫入時（例如放在 Program Files）改放 %LOCALAPPDATA%。"""
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    fallback, legacy = local / "電腦硬體監控工具", local / "電腦狀態監控"   # legacy：1.10.3 改名前的資料夾
    if not fallback.exists() and legacy.is_dir():
        try:
            legacy.rename(fallback)            # 改名前的設定與磁碟歷史搬到新資料夾
        except OSError:
            fallback = legacy                  # 搬不動（例如正在使用）就繼續用舊資料夾
    candidates = [ROOT / "data", fallback]
    for d in candidates:
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return d
        except OSError:
            continue
    return candidates[-1]


DATA = _pick_data_dir()

DEFAULTS = {
    "port": 8765,
    "interval": 1.0,          # 取樣間隔（秒）
    "history_minutes": 60,    # 保留多少分鐘的歷史
    "daily_hours": 8,         # 推估磁碟壽命時假設的每日開機時數
    "lhm_enabled": False,
    "open_mode": "app",       # app（獨立視窗）/ browser / none
    "always_on_top": False,   # 視窗一律在最上層
    "autostart_open": True,   # 開機啟動後是否開啟監控視窗（False：只在背景記錄）
    "autostart_admin": True,    # 開機啟動方式：True＝工作排程器（系統管理員權限），False＝登錄項（一般權限）
    "elevate_on_start": True,   # 手動啟動時自動要求系統管理員權限（跳出 UAC 確認；選「否」則以一般權限繼續）
    "ui_locked": False,       # 介面鎖定：不能拖曳調整項目順序（視窗位置仍會記住最後的狀態）
    "perf_order": [],         # 效能頁項目順序（項目 id 清單；空白＝預設順序）
    "summary_bounds": None,   # 摘要視窗上次的位置與大小 [x, y, 寬, 高]（螢幕座標，實體像素）
    "summary_size": None,     # 摘要視窗上次依內容調整後的大小 [寬, 高]（DIP）；開機啟動時直接以這個大小開啟，不會先開再縮放
    "summary_snap": True,     # 摘要視窗拖曳到螢幕邊緣附近放開時，磁吸貼齊邊緣
    "summary_transparency": 0,   # 摘要視窗透明度（%）：0 = 不透明；完整介面一律不透明
    "full_bounds": None,      # 完整介面上次的位置與大小 [x, y, 寬, 高]（螢幕座標，實體像素）
    "full_maximized": False,  # 完整介面上次是否最大化
    "ui": {},                 # 網頁的外觀偏好（深淺色、頁籤、時間範圍、上次是摘要或完整介面…），由網頁寫入；
                              # 存在這裡而不只存在瀏覽器，換連接埠、瀏覽器清除網站資料後仍會記得
    "fan_control": {},        # 風扇控制：控制感測器 id → {mode, fixed, source, points}（只能透過 /api/fans 修改）
}
MAX_TRANSPARENCY = 80     # 透明度上限（%）：再高就幾乎看不到視窗
SNAP_STRENGTH = 3                    # 磁吸強度倍數：1 = 1.8.6 的原始強度；3 = 強化 200%（1.8.7 起）
SNAP_DISTANCE = 24 * SNAP_STRENGTH   # 磁吸距離（DIP）：放開時看得到的邊框離螢幕邊緣這麼近就吸過去
SNAP_REBOUND = 3 * SNAP_STRENGTH     # 貼上邊緣後第一次反彈的最大高度（DIP）
SUMMARY_DEFAULT_SIZE = (800, 600)   # 還沒有記錄（summary_size）時，開機啟動視窗的初始大小；網頁載入後會依內容調整
RESTART_KEYS = {"interval", "history_minutes", "lhm_enabled", "port"}
# 網頁外觀偏好可以存的項目（值一律是網頁 localStorage 裡的字串）
UI_KEYS = {"theme", "tab", "win", "perfSel", "cpuView", "summary", "sumTab", "tempSel", "fanSel", "fcIdle"}

log = logging.getLogger("monitor")


def load_settings() -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads((DATA / "settings.json").read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        pass
    return s


def save_settings(s: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "settings.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


class WindowTracker:
    """管理「顯示本頁的 Edge 獨立視窗」：收合／展開時移動與調整大小，並記住摘要視窗的位置。

    網頁無法可靠地移動自己的視窗（Edge 已在執行時也會忽略啟動參數），所以由後端以 Windows API 處理。
    座標一律是實體像素（程式啟動時已設為 Per-Monitor DPI 感知）。
    """

    def __init__(self, app: "App") -> None:
        self.app = app
        self.lock = threading.Lock()
        self.clients: dict[str, dict] = {}
        self.anim = 0              # 動畫編號：新的動畫開始時中止舊的
        threading.Thread(target=self._loop, daemon=True, name="window-tracker").start()
        self.locations = LocationWatcher(self._on_location)

    def register(self, cid: str, token: str, summary: bool = False, restore: bool = False) -> dict:
        """summary：網頁目前是否為摘要介面（監控程式重新啟動後重新登記時，沿用網頁的狀態）。
        restore：網頁剛開啟、要以完整介面顯示：把視窗移回上次完整介面的位置與大小（或最大化）。"""
        if not cid or not (4 <= len(token) <= 40):
            return {"ok": False, "message": "參數錯誤"}
        deadline = time.time() + 2.0
        wins = find_windows_by_title(token)
        while not wins and time.time() < deadline:
            time.sleep(0.1)
            wins = find_windows_by_title(token)
        if not wins:
            return {"ok": False, "app_window": False}
        hwnd, title = wins[0]
        # Edge 獨立視窗的標題就是網頁標題；一般瀏覽器分頁的視窗標題後面還有「- Microsoft Edge」等字樣
        app_window = title.rstrip().endswith(token)
        if not app_window:
            return {"ok": False, "app_window": False}
        with self.lock:
            # 同一個視窗重新登記（網頁重新整理、監控程式重新啟動）時取代舊的登記，避免舊狀態干擾磁吸判斷
            self.clients = {k: v for k, v in self.clients.items() if is_window(v["hwnd"]) and v["hwnd"] != hwnd}
            self.clients[cid] = {"hwnd": hwnd, "summary": bool(summary), "full": None, "pending": None,
                                 "last": window_rect(hwnd), "quiet": 0.0, "moved": 0.0, "settling": False,
                                 "pin": bool(self.app.settings.get("always_on_top")), "pin_lost": False}
            self._apply_alpha(self.clients[cid])
            if restore and not summary:
                self._place_full(self.clients[cid])
        self.locations.watch(hwnd)
        return {"ok": True, "app_window": True}

    def _place_full(self, c: dict) -> bool:
        """把視窗放到上次完整介面的位置與大小；上次是最大化就在那個螢幕上最大化。沒有記錄（或螢幕已拔除）時回傳 False。"""
        h = c["hwnd"]
        b = self.app.settings.get("full_bounds")
        mx = bool(self.app.settings.get("full_maximized"))
        if b and rect_visible(*b):
            self._own_move(c, lambda: move_window(h, *b))
            if mx:
                maximize_window(h)
            log.info("full window placement restored: %s%s", b, " (maximized)" if mx else "")
            return True
        if mx:
            maximize_window(h)
            return True
        return False

    def hwnd(self, cid: str):
        c = self.clients.get(cid or "")
        return c["hwnd"] if c and is_window(c["hwnd"]) else None

    # ------------------------------------------------------------ 置頂
    def pin(self, cid: str, hwnds: list, on: bool) -> bool:
        """設定（或取消）置頂並確認結果，沒有生效就再試。

        必須和透明度、移動視窗共用同一個鎖：兩者同時修改同一個視窗的延伸樣式時，置頂偶爾會被蓋掉
        （1.10.5 以前開機時偶爾沒有置頂的原因）。
        """
        for i in range(5):
            if i:
                time.sleep(0.1)
            with self.lock:
                c = self.clients.get(cid or "")
                if c:
                    c["pin"] = on
                if on:
                    how = [force_topmost(h) for h in hwnds]
                    done = all(how)
                    if c and not done and not c["pin_lost"]:
                        log.info("topmost refused: %s", topmost_diag(c["hwnd"]))
                    if c:
                        c["pin_lost"] = not done       # 沒成功：_keep_pinned 會持續補上
                    if done and any(x != "direct" for x in how):
                        log.info("topmost set via %s", how)
                else:
                    done = all([set_topmost(h, False) and not is_topmost(h) for h in hwnds])
                if done:
                    return True
        return False

    def _keep_pinned(self, c: dict) -> None:
        """應該置頂的視窗如果不在最上層就補上（呼叫時已持有 lock）。只在狀態改變時寫入記錄。"""
        h = c["hwnd"]
        if not c["pin"] or is_topmost(h):
            c["pin_lost"] = False
            return
        how = force_topmost(h)
        if how or not c["pin_lost"]:
            log.info("topmost was lost, restored: %s", how or f"no ({topmost_diag(h)})")
        c["pin_lost"] = not how

    # ------------------------------------------------------------ 透明度
    def _apply_alpha(self, c, opaque: bool = False) -> None:
        """摘要介面套用設定的透明度；完整介面（或 opaque）一律不透明。"""
        t = 0 if opaque or not c["summary"] else self.app.settings.get("summary_transparency", 0)
        set_window_alpha(c["hwnd"], round(255 * (100 - t) / 100))

    def apply_opacity(self, opaque: bool = False) -> None:
        """設定改變時套用到所有已登記的視窗；opaque：全部恢復不透明（結束程式時）。"""
        with self.lock:
            for c in self.clients.values():
                if is_window(c["hwnd"]):
                    self._apply_alpha(c, opaque)

    @staticmethod
    def _fit_size(cur, size) -> tuple[int, int] | None:
        """網頁算出的摘要內容大小（CSS 像素）換算成視窗大小（實體像素）。

        視窗框線與標題列的大小 = 目前視窗大小 − 網頁目前的可視區域 × devicePixelRatio，
        不必知道 Edge 標題列、隱形邊框等細節。
        """
        if not cur or not isinstance(size, dict):
            return None
        try:
            w, h, iw, ih, dpr = (float(size[k]) for k in ("w", "h", "iw", "ih", "dpr"))
        except (KeyError, TypeError, ValueError):
            return None
        if not (200 <= w <= 4000 and 150 <= h <= 4000 and iw > 0 and ih > 0 and 0.5 <= dpr <= 5):
            return None
        fw, fh = cur[2] - iw * dpr, cur[3] - ih * dpr
        if not (0 <= fw <= 120 * dpr and 0 <= fh <= 200 * dpr):   # 視窗最大化等特殊狀態：用一般的框線大小估計
            fw, fh = 16 * dpr, 48 * dpr
        return math.ceil(w * dpr + fw), math.ceil(h * dpr + fh)

    def summary(self, cid: str, on: bool, size=None, from_full: bool = True) -> dict:
        """from_full：是否由完整介面收合（網頁一開啟就是摘要介面時為 False，此時目前視窗不是完整介面的大小，不能記下來）。"""
        with self.lock:
            c = self.clients.get(cid)
            if not c or not is_window(c["hwnd"]):
                return {"ok": False}
            h = c["hwnd"]
            scale = window_scale(h)
            cur = window_rect(h)
            if on:
                if from_full and not c["summary"] and cur:
                    state = window_state(h)
                    if state == "maximized":
                        c["full"] = "max"            # 展開時再最大化
                    elif state == "normal" and cur[2] > 640 * scale:
                        c["full"] = cur
                c["summary"] = True
                # 位置：上次摘要視窗的位置；大小：網頁依內容算出（剛好容納所有卡片，不需捲動）
                fit = self._fit_size(cur, size)
                b = self.app.settings.get("summary_bounds")
                if b and rect_visible(*b):
                    x, y, w, hh = b
                elif cur:
                    x, y = cur[0], cur[1]
                    w, hh = int(SUMMARY_DEFAULT_SIZE[0] * scale), int(SUMMARY_DEFAULT_SIZE[1] * scale)
                else:
                    return {"ok": False}
                off = frame_offsets(h)
                if fit:
                    x, y = self._anchored(x, y, w, hh, *fit, off)
                    w, hh = fit
                self._own_move(c, lambda: move_window(h, *fit_in_work_area(x, y, w, hh, off)))
                if fit:
                    self._remember_size(h)
                self._apply_alpha(c)
            else:
                if c["summary"]:
                    self._remember(c)
                c["summary"] = False
                self._apply_alpha(c)
                full = c["full"]
                if full == "max":
                    maximize_window(h)
                elif full and rect_visible(*full):
                    move_window(h, *full)
                elif self._place_full(c):
                    pass
                elif cur:
                    move_window(h, *fit_in_work_area(cur[0], cur[1], int(1440 * scale), int(920 * scale), frame_offsets(h)))
            c["pending"] = None
            return {"ok": True, "bounds": window_rect(h)}

    def fit(self, cid: str, size) -> dict:
        """摘要內容改變（例如多了一張卡片）時，調整摘要視窗大小；左上角位置不變，超出螢幕時往上移。"""
        with self.lock:
            c = self.clients.get(cid)
            if not c or not c["summary"] or not is_window(c["hwnd"]):
                return {"ok": False}
            h = c["hwnd"]
            if window_state(h) != "normal":
                return {"ok": False}
            cur = window_rect(h)
            fit = self._fit_size(cur, size)
            if not fit:
                return {"ok": False}
            off = frame_offsets(h)
            x, y = self._anchored(cur[0], cur[1], cur[2], cur[3], *fit, off)
            self._own_move(c, lambda: move_window(h, *fit_in_work_area(x, y, *fit, off)))
            self._remember_size(h)
            c["pending"] = None
            return {"ok": True, "bounds": window_rect(h)}

    @staticmethod
    def _anchored(x, y, w, h, nw, nh, off) -> tuple[int, int]:
        """改變大小後的左上角：原本貼齊螢幕右邊或下緣的視窗，改變大小後仍貼齊（左邊、上緣本來就不會動）。"""
        vx, vy, vr, vb = x + off[0], y + off[1], x + w - off[2], y + h - off[3]
        wa = work_area(vx, vy, vr - vx, vb - vy)
        if not wa:
            return x, y
        left, top, right, bottom = wa
        if abs(vr - right) <= 3 and abs(vx - left) > 3:
            x = right + off[2] - nw
        if abs(vb - bottom) <= 3 and abs(vy - top) > 3:
            y = bottom + off[3] - nh
        return x, y

    # ------------------------------------------------------------ 磁吸
    # 不依賴「開始拖曳／放開」事件（Edge 視窗不一定送出），改為：摘要視窗的位置有變化、
    # 之後 0.18 秒不再變化且滑鼠按鍵已放開，就當作拖曳結束。程式自己移動視窗時不算。
    def _client_of(self, hwnd):
        for c in list(self.clients.values()):
            if c["hwnd"] == hwnd:
                return c
        return None

    @staticmethod
    def _own_move(c, fn) -> None:
        c["quiet"] = time.time() + 0.6
        fn()
        c["last"] = window_rect(c["hwnd"])
        c["quiet"] = time.time() + 0.6

    def _on_location(self, hwnd) -> None:
        c = self._client_of(hwnd)
        if not c or not c["summary"] or time.time() < c["quiet"]:
            return
        c["moved"] = time.time()
        if not c["settling"]:
            c["settling"] = True
            threading.Thread(target=self._settle, args=(c,), daemon=True, name="snap-settle").start()

    def _settle(self, c) -> None:
        h = c["hwnd"]
        try:
            while is_window(h):
                time.sleep(0.04)
                if time.time() - c["moved"] >= 0.18 and not mouse_button_down():
                    break
            else:
                return
            self._on_move_end(c)
        finally:
            c["settling"] = False

    def _on_move_end(self, c) -> None:
        """摘要視窗拖曳後放開：看得到的邊框離螢幕邊緣在磁吸距離內就吸過去（調整大小時不吸）。"""
        hwnd = c["hwnd"]
        r = window_rect(hwnd)
        last, c["last"] = c.get("last"), r
        if not r or not c["summary"] or r == last or window_state(hwnd) != "normal":
            return
        if last and (last[2], last[3]) != (r[2], r[3]):
            return                               # 調整了大小（或被 Windows 貼齊版面改變大小）：不處理
        if not self.app.settings.get("summary_snap", True):
            return
        target = self._snap_target(hwnd, r)
        if target:
            self.anim += 1
            self._animate(c, r[0], r[1], *target, self.anim)

    @staticmethod
    def _snap_target(hwnd, r) -> tuple[int, int, int, int] | None:
        """回傳 (x, y, sx, sy)：吸附後的左上角，與每個方向的反彈方向（往螢幕內側 ±1；0 = 該方向不吸附）。"""
        off = frame_offsets(hwnd)
        thr = SNAP_DISTANCE * window_scale(hwnd)
        vx, vy, vr, vb = r[0] + off[0], r[1] + off[1], r[0] + r[2] - off[2], r[1] + r[3] - off[3]
        wa = work_area(vx, vy, vr - vx, vb - vy)
        if not wa:
            return None
        left, top, right, bottom = wa

        def axis(near, far):
            # 取比較近的一邊（太靠近邊緣或稍微超出去都會被吸回剛好貼齊）；反彈方向朝螢幕內側
            d, s = min((near, 1), (far, -1), key=lambda e: abs(e[0]))
            return (d, s) if d and abs(d) <= thr else (0, 0)

        dx, sx = axis(left - vx, right - vr)
        dy, sy = axis(top - vy, bottom - vb)
        if not dx and not dy:
            return None
        return r[0] + dx, r[1] + dy, sx, sy

    def _animate(self, c, x0, y0, x1, y1, sx, sy, anim_id) -> None:
        """像被磁鐵吸過去：起步慢、越靠近吸力越強（越來越快），撞上邊緣後往螢幕內側彈兩下（第二下較小）再停住。

        sx、sy：每個方向的反彈方向（0 = 該方向沒有吸附）。按下滑鼠就停止。
        """
        hwnd = c["hwnd"]
        scale = window_scale(hwnd)
        thr = SNAP_DISTANCE * scale
        dx, dy = x1 - x0, y1 - y0
        pull = 0.07 + 0.11 * min(1.0, math.hypot(dx, dy) / thr)           # 70～180 毫秒，距離越遠越久
        # 反彈高度：吸過來的距離越遠撞得越用力（最少為最大值的 40%）
        ax = sx * SNAP_REBOUND * scale * (0.4 + 0.6 * min(1.0, abs(dx) / thr))
        ay = sy * SNAP_REBOUND * scale * (0.4 + 0.6 * min(1.0, abs(dy) / thr))
        # 兩次彈跳 (高度比例, 時間)：第二下高度 30%，時間依等加速度運動與 √高度 成正比
        hops = ((1.0, 0.13), (0.3, 0.13 * math.sqrt(0.3)))
        end = pull + sum(d for _h, d in hops)
        with fine_timer():
            t0 = time.perf_counter()
            while self.anim == anim_id and is_window(hwnd) and not mouse_button_down():
                c["quiet"] = time.time() + 0.6
                t = time.perf_counter() - t0
                if t >= end:
                    break
                if t < pull:
                    p = (t / pull) ** 3                                       # 吸力隨距離縮短而增強：越來越快
                    set_window_pos(hwnd, round(x0 + dx * p), round(y0 + dy * p))
                else:
                    u, k = t - pull, 0.0
                    for h, d in hops:
                        if u < d:
                            k = h * 4 * (u / d) * (1 - u / d)                  # 拋物線：彈起、減速、落回邊緣
                            break
                        u -= d
                    set_window_pos(hwnd, round(x1 + ax * k), round(y1 + ay * k))
                time.sleep(0.008)
            if self.anim == anim_id and is_window(hwnd) and not mouse_button_down():
                set_window_pos(hwnd, x1, y1)
            c["last"] = window_rect(hwnd)
            c["quiet"] = time.time() + 0.6

    def _remember_size(self, h) -> None:
        r = window_rect(h)
        if not r:
            return
        scale = window_scale(h)
        size = [round(r[2] / scale), round(r[3] / scale)]
        old = self.app.settings.get("summary_size")
        if not (isinstance(old, list) and len(old) == 2 and abs(old[0] - size[0]) <= 2 and abs(old[1] - size[1]) <= 2):
            self.app.update_settings({"summary_size": size})

    def _remember(self, c: dict) -> None:
        h = c["hwnd"]
        if not is_window(h) or window_state(h) != "normal":
            return
        r = window_rect(h)
        if r and r != self.app.settings.get("summary_bounds") and _valid_bounds(r):
            self.app.update_settings({"summary_bounds": r})
            log.info("summary window placement saved: %s", r)

    def _remember_full(self, c: dict) -> None:
        """完整介面：最大化狀態立即記住；一般狀態下位置連續兩次相同（已放開滑鼠）才記住位置與大小。"""
        h = c["hwnd"]
        st = window_state(h)
        s = self.app.settings
        if st == "maximized":
            c["pending_full"] = None
            if not s.get("full_maximized"):
                self.app.update_settings({"full_maximized": True})
                log.info("full window placement saved: maximized")
            return
        if st != "normal":                       # 最小化：不動
            c["pending_full"] = None
            return
        r = window_rect(h)
        if r is not None and r == c.get("pending_full") and r[2] > 640 * window_scale(h) and _valid_bounds(r):
            if r != s.get("full_bounds") or s.get("full_maximized"):
                self.app.update_settings({"full_bounds": r, "full_maximized": False})
                log.info("full window placement saved: %s", r)
        c["pending_full"] = r

    def _loop(self) -> None:
        # 視窗被移動或調整大小後，位置連續兩次相同（已放開滑鼠）才儲存：摘要與完整介面各自記住最後的位置
        while True:
            time.sleep(1.5)
            with self.lock:
                for cid, c in list(self.clients.items()):
                    h = c["hwnd"]
                    if not is_window(h):
                        del self.clients[cid]
                        continue
                    self._keep_pinned(c)
                    if not c["summary"]:
                        c["pending"] = None
                        self._remember_full(c)
                        continue
                    if window_state(h) != "normal":
                        c["pending"] = None
                        continue
                    r = window_rect(h)
                    if r is not None and r == c["pending"]:
                        self._remember(c)
                    c["pending"] = r


class App:
    def __init__(self, args) -> None:
        self.args = args
        self.settings = load_settings()
        if args.port:
            self.settings["port"] = args.port
        self.interval = float(self.settings["interval"])
        cap = int(self.settings["history_minutes"] * 60 / self.interval) + 1
        self.reg = Registry(cap)
        self.web_dir = WEB
        self.started = time.time()
        lhm = LHMProvider(self.reg, self.settings, LIB_LHM)
        self.providers = [
            StorageProvider(self.reg, self.settings, DATA),
            SystemProvider(self.reg, self.settings),
            NvidiaProvider(self.reg, self.settings),
            BatteryProvider(self.reg, self.settings),
            HPWmiProvider(self.reg, self.settings),
            HWiNFOProvider(self.reg, self.settings),
            lhm,
        ]
        self.collector = Collector(self.reg, self.providers, self.interval)
        self.fans = FanController(self.reg, self.settings, lhm, lambda: save_settings(self.settings))
        self.pawnio = pawnio.Installer(str(PAWNIO_SETUP))
        self.collector.after_push.append(self.fans.tick)
        self.windows = WindowTracker(self)
        self.httpd = None
        self.port = int(self.settings["port"])

    # ---------------------------------------------------------------- API 用
    def status(self) -> dict:
        sysinfo = self.reg.extra.get("system") or {}
        return {
            "app": APP_ID, "version": VERSION, "admin": is_admin(), "pid": os.getpid(),
            "computer": platform.node(), "os": (sysinfo.get("os") or {}).get("Caption") or platform.platform(),
            "board": sysinfo.get("board"), "bios": sysinfo.get("bios"),
            "interval": self.interval, "capacity": self.reg.capacity, "started": self.started,
            "ready": self.collector.ready.is_set(),
            "providers": [p.describe() for p in self.providers],
            "settings": self.settings, "restart_keys": sorted(RESTART_KEYS),
            "autostart": self.autostart_state(),
        }

    # ---------------------------------------------------------------- 開機啟動
    @staticmethod
    def autostart_parts() -> tuple[str, str]:
        """登入時要執行的程式與參數。原始碼版用 pythonw（沒有命令視窗）執行 run_monitor.py。"""
        if FROZEN:
            return sys.executable, "--autostart"
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        return str(pyw if pyw.exists() else exe), f'"{ROOT / "run_monitor.py"}" --autostart'

    @classmethod
    def autostart_command(cls) -> str:
        exe, args = cls.autostart_parts()
        return f'"{exe}" {args}'

    def autostart_state(self, refresh: bool = False) -> dict:
        # 查詢工作排程器要約 1 秒，結果快取 30 秒（設定變更時立即重新查詢）
        now = time.time()
        cache = getattr(self, "_task_cache", None)
        if refresh or cache is None or now - cache[0] > 30:
            cache = (now, autostart.task_read(), autostart.read())
            self._task_cache = cache
        task, run = cache[1], cache[2]
        exe, args = self.autostart_parts()
        if task is not None:
            mode = "admin"
            command = None if task.get("unreadable") else f'"{task.get("execute", "")}" {task.get("arguments", "")}'.strip()
            stale = bool(command) and (task.get("execute", "").lower() != exe.lower()
                                       or (task.get("arguments") or "").strip().lower() != args.strip().lower())
        elif run is not None:
            mode = "normal"
            command = run
            # 程式被搬移後，登錄的路徑會失效；前端會提示重新開啟開關以更新
            stale = run.strip().lower() != self.autostart_command().strip().lower()
        else:
            mode, command, stale = None, None, False
        return {
            "enabled": mode is not None, "mode": mode, "command": command, "stale": stale,
            "both": task is not None and run is not None,
            "console": False,          # exe 版（1.9.3 起不帶命令視窗）與原始碼版（pythonw）開機啟動都在背景執行
            "can_admin": is_admin(),   # 建立／移除「系統管理員權限」的開機工作需要目前以系統管理員執行
        }

    def _migrate_autostart(self) -> None:
        """改名前（「電腦狀態監控」）建立的開機啟動：以新名稱重新建立並移除舊的（啟動時在背景執行一次）。"""
        exe, args = self.autostart_parts()
        try:
            done = autostart.migrate_legacy(self.autostart_command(), exe, args, str(ROOT), is_admin())
        except Exception as e:  # noqa: BLE001 — 搬移失敗不影響監控
            log.warning("autostart migration failed: %s", e)
            return
        if done:
            log.info("autostart migrated to new name: %s", "、".join(done))
            self.autostart_state(refresh=True)

    def set_autostart(self, enabled: bool, admin: bool | None = None) -> dict:
        """開啟／關閉開機啟動；admin=True 用工作排程器（系統管理員權限），False 用登錄項（一般權限）。"""
        cur = self.autostart_state(refresh=True)
        task_exists = cur["mode"] == "admin"
        notice = ""
        if admin is None:
            admin = cur["mode"] == "admin" if cur["enabled"] else bool(self.settings.get("autostart_admin"))
            if enabled and admin and not task_exists and not is_admin():
                # 預設是系統管理員方式，但目前沒有權限建立工作排程（例如啟動時在 UAC 選了「否」）：先改用一般權限
                admin = False
                notice = "目前不是以系統管理員執行，已改用一般權限的開機啟動；以系統管理員重新啟動後可再切換。"
        need_admin = (enabled and admin) or task_exists
        if need_admin and not is_admin():
            return {"ok": False, "message": "建立或移除「以系統管理員身分」的開機工作需要系統管理員權限，請先按「以系統管理員重新啟動」。",
                    **cur}
        try:
            if enabled and admin:
                exe, args = self.autostart_parts()
                ok, msg = autostart.task_create(exe, args, str(ROOT))
                if not ok:
                    return {"ok": False, "message": f"無法建立工作排程：{msg}", **self.autostart_state(refresh=True)}
                autostart.disable()            # 移除一般權限的登錄項，避免登入時啟動兩次
            elif enabled:
                autostart.enable(self.autostart_command())
                if task_exists:
                    ok, msg = autostart.task_delete()
                    if not ok:
                        return {"ok": False, "message": f"無法移除工作排程：{msg}", **self.autostart_state(refresh=True)}
            else:
                autostart.disable()
                if task_exists:
                    ok, msg = autostart.task_delete()
                    if not ok:
                        return {"ok": False, "message": f"無法移除工作排程：{msg}", **self.autostart_state(refresh=True)}
        except OSError as e:
            return {"ok": False, "message": f"無法寫入登錄：{e}", **self.autostart_state(refresh=True)}
        if enabled:
            self.update_settings({"autostart_admin": bool(admin)})
        log.info("autostart %s (%s)", "enabled" if enabled else "disabled", "admin task" if admin else "run key")
        return {"ok": True, "notice": notice, **self.autostart_state(refresh=True)}

    def update_settings(self, body: dict) -> dict:
        changed_restart = False
        for k, v in body.items():
            if k not in DEFAULTS or k == "fan_control":   # 風扇控制有自己的 API 與驗證
                continue
            if k in ("interval",):
                v = min(10.0, max(0.5, float(v)))
            elif k in ("history_minutes",):
                v = int(min(24 * 60, max(5, int(v))))
            elif k == "daily_hours":
                v = min(24.0, max(0.5, float(v)))
            elif k in ("lhm_enabled", "always_on_top", "autostart_open", "ui_locked",
                       "autostart_admin", "elevate_on_start", "summary_snap", "full_maximized"):
                v = bool(v)
            elif k == "perf_order":
                if not isinstance(v, list):
                    continue
                v = [str(x)[:120] for x in v[:100]]
            elif k in ("summary_bounds", "full_bounds"):
                v = _valid_bounds(v)
                if v is None:
                    continue
            elif k == "ui":
                if not isinstance(v, dict):
                    continue
                merged = dict(self.settings.get("ui") or {})
                for kk, vv in v.items():
                    if kk not in UI_KEYS:
                        continue
                    if vv is None:
                        merged.pop(kk, None)
                    elif isinstance(vv, str) and len(vv) <= 8000:
                        merged[kk] = vv
                v = merged
            elif k == "summary_transparency":
                try:
                    v = int(min(MAX_TRANSPARENCY, max(0, round(float(v)))))
                except (TypeError, ValueError):
                    continue
            elif k == "summary_size":
                try:
                    v = [int(round(float(n))) for n in v][:2]
                except (TypeError, ValueError):
                    continue
                if len(v) != 2 or not all(200 <= n <= 4000 for n in v):
                    continue
            if self.settings.get(k) != v:
                self.settings[k] = v
                if k in RESTART_KEYS:
                    changed_restart = True
                if k == "summary_transparency":
                    self.windows.apply_opacity()
        save_settings(self.settings)
        return {"ok": True, "restart_required": changed_restart, "settings": self.settings}

    def topmost(self, on: bool, token: str, cid: str = "") -> dict:
        """把顯示本頁的瀏覽器視窗設為（或取消）最上層。

        已登記的獨立視窗直接使用記下的視窗代碼；否則由網頁暫時把標題加上 token，
        這裡依 token 找到「正在顯示本頁」的那個視窗，避免影響其他視窗。
        """
        known = self.windows.hwnd(cid)
        if known:
            wins = [(known, "")]
        else:
            if not (4 <= len(token) <= 40):
                return {"ok": False, "message": "參數錯誤"}
            deadline = time.time() + 2.0
            wins = find_windows_by_title(token)
            while not wins and time.time() < deadline:
                time.sleep(0.1)
                wins = find_windows_by_title(token)
        if not wins:
            return {"ok": False, "message": "找不到顯示本頁的視窗（目前的瀏覽器或預覽環境不支援）"}
        ok = self.windows.pin(cid, [h for h, _ in wins], on)
        state = [is_topmost(h) for h, _ in wins]
        log.info("topmost=%s on %d window(s): %s", on, len(wins), ok)
        # pending：Windows 暫時拒絕，但視窗由後端管理，會每 1.5 秒自動重試到成功
        pending = bool(on and not ok and known)
        return {"ok": ok, "pending": pending, "count": len(wins), "topmost": all(state),
                "message": "" if ok else "Windows 暫時不允許置頂，會自動重試" if pending
                else "設定失敗（視窗可能屬於權限較高的程式）"}

    # ---------------------------------------------------------------- PawnIO 驅動
    def pawnio_state(self) -> dict:
        return {"status": pawnio.status(), "install": self.pawnio.snapshot(), "admin": is_admin(),
                "lhm_enabled": bool(self.settings.get("lhm_enabled")), "winget": bool(pawnio._winget()),
                "bundled": self.pawnio.has_bundled()}

    def pawnio_install(self) -> dict:
        """一鍵安裝 PawnIO：完成後自動啟用 LibreHardwareMonitor 並重新啟動本程式（沿用系統管理員權限）。"""
        if not is_admin():
            return {"ok": False, "message": "安裝驅動需要系統管理員權限，請先按「以系統管理員重新啟動」。"}

        def done() -> None:
            if not self.settings.get("lhm_enabled"):
                self.settings["lhm_enabled"] = True
                save_settings(self.settings)
            threading.Timer(3.0, self.relaunch, args=(False,)).start()   # 留時間讓網頁讀到「安裝完成」

        r = self.pawnio.start(done)
        return {**r, "state": self.pawnio_state()}

    def relaunch(self, elevated: bool) -> tuple[bool, str]:
        # --no-elevate：重新啟動不再跳出 UAC（從系統管理員執行個體啟動的子程序本來就會沿用系統管理員權限）
        args = ([] if FROZEN else ["-m", "monitor"]) + ["--wait-port", "--no-browser", "--no-elevate",
                                                         "--port", str(self.port)]
        if elevated:
            ok, msg = relaunch_elevated(args, str(ROOT))
        else:
            try:
                exe = sys.executable
                subprocess.Popen([exe, *args], cwd=str(ROOT), creationflags=0x00000200)  # CREATE_NEW_PROCESS_GROUP
                ok, msg = True, "重新啟動中"
            except OSError as e:
                ok, msg = False, str(e)
        if ok:
            threading.Timer(0.5, self.shutdown).start()
        return ok, msg

    def shutdown(self) -> None:
        log.info("shutting down")
        self.fans.release_all()   # 先把風扇交還 BIOS／驅動，再停止取樣（之後的 os._exit 不會執行 atexit）
        self.collector.stop_event.set()
        if self.httpd:
            threading.Thread(target=self.httpd.shutdown, daemon=True).start()
        time.sleep(0.8)
        os._exit(0)

    def _open(self, url: str) -> None:
        """開啟監控視窗：沿用上次關閉時的介面（摘要或完整）。

        網頁載入後會向後端登記視窗，由後端移到上次記住的位置與大小（Edge 已在執行時會忽略 --window-position，
        所以不依賴啟動參數定位；--window-size 只是讓第一個畫面接近最後的大小）。
        """
        mode = self.settings.get("open_mode", "app")
        ui = self.settings.get("ui") or {}
        if str(ui.get("summary", "0")) == "1":
            size = self.settings.get("summary_size")
            ok = isinstance(size, list) and len(size) == 2 and all(isinstance(v, (int, float)) and 200 <= v <= 4000 for v in size)
            open_ui(url + "?view=summary", mode, size=size if ok else SUMMARY_DEFAULT_SIZE)
        else:
            open_ui(url, mode)

    # ---------------------------------------------------------------- 啟動
    def _elevate_at_start(self) -> bool:
        """手動啟動且不是系統管理員時，改以系統管理員身分重新啟動自己（跳出 UAC 確認）。

        回傳 True 表示已交給新的系統管理員執行個體，本程序應直接結束；
        使用者在 UAC 選「否」或提權失敗時回傳 False，以一般權限繼續執行。
        開機啟動（權限由開機啟動方式決定）、程式內的重新啟動，以及 --no-elevate 都不會要求。
        """
        a = self.args
        if is_admin() or a.no_elevate or a.autostart or a.wait_port or not self.settings.get("elevate_on_start", True):
            return False
        args = ([] if FROZEN else ["-m", "monitor"]) + sys.argv[1:] + ["--no-elevate"]
        print("正在要求系統管理員權限（Windows 會跳出 UAC 確認視窗）…")
        ok, msg = relaunch_elevated(args, str(ROOT))
        if ok:
            log.info("relaunched elevated at startup")
            print("已改以系統管理員身分啟動，由新的監控程式接手。")
            return True
        log.info("startup elevation not granted: %s", msg)
        print(f"未取得系統管理員權限（{msg}），以一般權限繼續執行。")
        return False

    def _to_background(self) -> bool:
        """start.bat 使用（--background）：未提權時改由 pythonw 執行，讓命令視窗可以關閉。回傳 True 表示已交接。"""
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        if not self.args.background or FROZEN or exe.name.lower() != "python.exe" or not pyw.exists():
            return False
        args = [a for a in sys.argv[1:] if a not in ("--background", "--no-elevate")] + ["--no-elevate"]
        subprocess.Popen([str(pyw), str(ROOT / "run_monitor.py"), *args], cwd=str(ROOT))
        print("已在背景執行。要結束請按「資料來源與設定」頁的「結束程式」。")
        return True

    def run(self) -> None:
        if self.args.autostart:
            # 由「開機啟動」執行：命令視窗縮到工作列；設定為只在背景記錄時不開監控視窗
            log.info("launched by autostart (open window: %s)", self.settings.get("autostart_open", True))
            minimize_console()
            if not self.settings.get("autostart_open", True):
                self.args.no_browser = True
        url = f"http://127.0.0.1:{self.port}/"
        other = None if self.args.wait_port else existing_instance(self.port)
        if other:
            if version_tuple(other.get("version")) >= version_tuple(VERSION):
                print(f"已有執行中的監控程式：{url}")
                if not self.args.no_browser:
                    self._open(url)
                return
        if self._elevate_at_start() or self._to_background():
            return
        if other:
            # 執行中的是舊版：請它結束，由新版接手同一個埠（已開啟的視窗會自動重新連線）
            print(f"偵測到舊版監控程式（{other.get('version')}）正在執行，改由新版 {VERSION} 接手…")
            log.info("replacing older instance %s (pid %s)", other.get("version"), other.get("pid"))
            request_quit(self.port)
            self.args.wait_port = True
        deadline = time.time() + (20 if self.args.wait_port else 0)
        while True:
            try:
                self.httpd = make_server(self, self.port)
                break
            except OSError:
                if time.time() < deadline:
                    time.sleep(0.5)
                    continue
                if self.args.wait_port:
                    raise
                self.port += 1
                if self.port > int(self.settings["port"]) + 20:
                    raise
        url = f"http://127.0.0.1:{self.port}/"
        self.collector.start()
        log.info("listening on %s (admin=%s)", url, is_admin())
        threading.Thread(target=self._migrate_autostart, daemon=True, name="autostart-migrate").start()
        print("=" * 60)
        print(" 電腦硬體監控工具 已啟動")
        print(f" 網址：{url}")
        print(f" 系統管理員權限：{'是' if is_admin() else '否（部分感測器需要）'}")
        print(" 關閉此視窗即可結束程式")
        print("=" * 60)
        if not self.args.no_browser and self.settings.get("open_mode") != "none":
            threading.Timer(0.8, self._open, args=(url,)).start()
        try:
            self.httpd.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            self.fans.release_all()
            self.collector.stop_event.set()


def existing_instance(port: int) -> dict | None:
    """若該埠上已有本程式在執行，回傳它的狀態（含版本）。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1.5) as r:
            st = json.loads(r.read())
            return st if st.get("app") == APP_ID else None
    except Exception:  # noqa: BLE001
        return None


def request_quit(port: int) -> None:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-Requested-With": APP_ID})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:  # noqa: BLE001
        pass


def version_tuple(v) -> tuple:
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def _find_edge() -> str | None:
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                p = winreg.QueryValue(k, None)
                if p and os.path.exists(p):
                    return p
        except OSError:
            pass
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(p):
            return p
    return shutil.which("msedge")


def open_ui(url: str, mode: str, size=(1440, 920), pos=None) -> None:
    elevated = is_admin()
    if mode == "app":
        edge = _find_edge()
        if edge:
            args = [edge, f"--app={url}", f"--window-size={int(size[0])},{int(size[1])}"]
            if pos:
                args.append(f"--window-position={int(pos[0])},{int(pos[1])}")
            # 監控程式以系統管理員執行時，用一般權限開 Edge（瀏覽器不該跟著提權）
            if elevated and launch_unelevated(subprocess.list2cmdline(args)):
                return
            if elevated:
                log.warning("could not launch Edge unelevated; falling back to direct launch")
            try:
                subprocess.Popen(args, close_fds=True)
                return
            except OSError:
                pass
    if elevated and launch_unelevated(subprocess.list2cmdline(["explorer.exe", url])):
        return
    import webbrowser
    webbrowser.open(url)


def _valid_bounds(v):
    """檢查 [x, y, 寬, 高]；不合理時回傳 None。"""
    try:
        x, y, w, h = (int(round(float(n))) for n in v)
    except (TypeError, ValueError):
        return None
    if not (-20000 <= x <= 20000 and -20000 <= y <= 20000 and 200 <= w <= 6000 and 150 <= h <= 6000):
        return None
    return [x, y, w, h]


def setup_logging() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(DATA / "monitor.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(fh)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="monitor", description="電腦硬體監控工具")
    ap.add_argument("--port", type=int, default=0, help="HTTP 埠（預設 8765）")
    ap.add_argument("--no-browser", action="store_true", help="不自動開啟視窗")
    ap.add_argument("--wait-port", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--autostart", action="store_true", help="由開機啟動執行（命令視窗最小化）")
    ap.add_argument("--no-elevate", action="store_true", help="不要求系統管理員權限（以目前權限執行）")
    ap.add_argument("--background", action="store_true", help="啟動後改在背景執行，不佔用命令視窗（start.bat 使用）")
    args = ap.parse_args(argv)
    set_dpi_aware()   # 以實體像素處理視窗位置（必須最先執行）
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    else:  # pythonw
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
        sys.stderr = sys.stdout
    setup_logging()
    App(args).run()
