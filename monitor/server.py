"""本機 HTTP 伺服器（只綁定 127.0.0.1）：提供網頁介面與 JSON API。"""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import json
import logging
import math
import mimetypes
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("monitor")
APP_ID = "hwmonitor-tw"


class Handler(BaseHTTPRequestHandler):
    app = None  # 由 make_server 設定
    server_version = "HWMonitor/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 安靜模式
        pass

    # ---------------------------------------------------------------- 共用
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _send(self, code: int, body: bytes, ctype: str, cache: bool = False, extra: dict | None = None) -> None:
        gz = "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 2048
        if gz:
            body = gzip.compress(body, 5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=60" if cache else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=_default).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    # ---------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        u = urlparse(self.path)
        qs = {k: v[-1] for k, v in parse_qs(u.query).items()}
        app = self.app
        try:
            if u.path == "/api/status":
                return self._json(app.status())
            if u.path == "/api/meta":
                return self._json(app.reg.meta())
            if u.path == "/api/data":
                since = int(qs.get("since", "-1"))
                window = int(qs.get("window", "600"))
                return self._json(app.reg.data(since, window))
            if u.path == "/api/fans":
                return self._json(app.fans.state())
            if u.path == "/api/pawnio":
                return self._json(app.pawnio_state())
            if u.path == "/api/disks":
                # 拔掉的磁碟立即從清單消失，與資訊卡片一致（SMART 清單每幾次取樣才更新一次）
                disks = [d for d in app.reg.extra.get("disks", []) if d["hw"] in app.reg.hardware]
                return self._json({"disks": disks, "settings": {
                    "daily_hours": app.settings.get("daily_hours", 8)}})
            if u.path == "/api/export.csv":
                return self._export(int(qs.get("window", "600")))
            return self._static(u.path)
        except ConnectionError:   # 用戶端中途關閉連線（含 Windows 的 WinError 10053），不是錯誤
            return None
        except Exception as e:  # noqa: BLE001
            log.exception("GET %s failed", u.path)
            try:
                return self._json({"error": str(e)}, 500)
            except ConnectionError:
                return None

    def _static(self, path: str) -> None:
        web = self.app.web_dir
        if path in ("/", ""):
            path = "/index.html"
        p = (web / path.lstrip("/")).resolve()
        if web.resolve() not in p.parents or not p.is_file():
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        return self._send(200, p.read_bytes(), ctype)

    def _export(self, window: int) -> None:
        sensors, hws, rows = self.app.reg.history_rows(window)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["時間"] + [f"{(h.name if h else s.hw)} - {s.name}" + (f" [{s.unit}]" if s.unit else "")
                               for s, h in zip(sensors, hws)])
        for r in rows:
            t = dt.datetime.fromtimestamp(r[0]).strftime("%Y-%m-%d %H:%M:%S")
            w.writerow([t] + ["" if math.isnan(v) else f"{v:.6g}" for v in r[1:]])
        name = dt.datetime.now().strftime("hwmonitor_%Y%m%d_%H%M%S.csv")
        body = ("﻿" + buf.getvalue()).encode("utf-8")
        self._send(200, body, "text/csv; charset=utf-8",
                   extra={"Content-Disposition": f'attachment; filename="{name}"'})

    # ---------------------------------------------------------------- POST
    def do_POST(self) -> None:  # noqa: N802
        # 只接受本機並帶自訂標頭的請求（避免其他網站跨站觸發）
        if not self._host_ok() or self.headers.get("X-Requested-With") != APP_ID:
            return self._send(403, b"forbidden", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        u = urlparse(self.path)
        app = self.app
        try:
            if u.path == "/api/reset":
                app.reg.reset_stats()
                return self._json({"ok": True})
            if u.path == "/api/settings":
                return self._json(app.update_settings(body))
            if u.path == "/api/autostart":
                admin = body.get("admin")
                return self._json(app.set_autostart(bool(body.get("enabled")), None if admin is None else bool(admin)))
            if u.path == "/api/topmost":
                return self._json(app.topmost(bool(body.get("on")), str(body.get("token") or ""),
                                              str(body.get("cid") or "")))
            if u.path == "/api/window/register":
                return self._json(app.windows.register(str(body.get("cid") or ""), str(body.get("token") or ""),
                                                       bool(body.get("summary")), bool(body.get("restore"))))
            if u.path == "/api/window/summary":
                return self._json(app.windows.summary(str(body.get("cid") or ""), bool(body.get("on")), body.get("size"),
                                                      bool(body.get("from_full", True))))
            if u.path == "/api/window/fit":
                return self._json(app.windows.fit(str(body.get("cid") or ""), body.get("size")))
            if u.path == "/api/fans":
                return self._json(app.fans.configure(body))
            if u.path == "/api/pawnio/install":
                return self._json(app.pawnio_install())
            if u.path == "/api/fans/reset":
                return self._json(app.fans.reset_all())
            if u.path == "/api/elevate":
                ok, msg = app.relaunch(elevated=True)
                return self._json({"ok": ok, "message": msg})
            if u.path == "/api/restart":
                ok, msg = app.relaunch(elevated=False)
                return self._json({"ok": ok, "message": msg})
            if u.path == "/api/quit":
                app.windows.apply_opacity(opaque=True)   # 結束程式：留下的視窗恢復不透明
                threading.Timer(0.3, app.shutdown).start()
                return self._json({"ok": True})
            return self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            log.exception("POST %s failed", u.path)
            return self._json({"error": str(e)}, 500)


def _default(o):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, Path):
        return str(o)
    return str(o)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        # Windows：避免與另一個執行個體共用同一個埠
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(app, port: int) -> Server:
    Handler.app = app
    return Server(("127.0.0.1", port), Handler)


mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
