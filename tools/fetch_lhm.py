"""下載 LibreHardwareMonitorLib 及其相依 DLL（.NET Framework 4.7.2 版）到 lib/lhm。

只從 nuget.org 官方套件庫下載。執行方式：
    .venv\\Scripts\\python.exe tools\\fetch_lhm.py
"""
from __future__ import annotations

import io
import json
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "lib" / "lhm"
FEED = "https://api.nuget.org/v3-flatcontainer"
MAIN_PACKAGE = ("LibreHardwareMonitorLib", "0.9.6")

# 依序嘗試的目標框架資料夾（.NET Framework 4.8 可載入這些）
TFM_PREFERENCE = ["net472", "net471", "net47", "net462", "net461", "net46", "net45", "netstandard2.0"]
GROUP_PREFERENCE = [".NETFramework4.7.2", ".NETFramework4.6.2", ".NETFramework4.6.1", ".NETStandard2.0"]


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "hwmonitor-fetch/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def pick_deps(nuspec: bytes) -> list[tuple[str, str]]:
    root = ET.fromstring(nuspec)
    ns = {"n": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
    q = (lambda t: f"n:{t}") if ns else (lambda t: t)
    deps_el = root.find(f"{q('metadata')}/{q('dependencies')}", ns)
    if deps_el is None:
        return []
    groups = {g.get("targetFramework", ""): g for g in deps_el.findall(q("group"), ns)}
    for name in GROUP_PREFERENCE:
        if name in groups:
            return [(d.get("id"), d.get("version").strip("[]()").split(",")[0])
                    for d in groups[name].findall(q("dependency"), ns)]
    return []


def main() -> int:
    DEST.mkdir(parents=True, exist_ok=True)
    seen: dict[str, str] = {}
    queue = [MAIN_PACKAGE]
    while queue:
        pid, ver = queue.pop(0)
        key = pid.lower()
        if key in seen:
            # 保留較新的版本
            if tuple(map(int, ver.split(".")[:3])) <= tuple(map(int, seen[key].split(".")[:3])):
                continue
        seen[key] = ver
        url = f"{FEED}/{key}/{ver}/{key}.{ver}.nupkg"
        print(f"下載 {pid} {ver} ...")
        data = http_get(url)
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        nuspec_name = next(n for n in names if n.endswith(".nuspec"))
        queue.extend(pick_deps(z.read(nuspec_name)))
        chosen = None
        # 先找 runtimes/win-x64/lib/<tfm>/，再找 lib/<tfm>/
        for prefix, depth in (("runtimes/win-x64/lib/", 3), ("lib/", 1)):
            lib_files = [n for n in names if n.lower().startswith(prefix) and n.lower().endswith(".dll")]
            for tfm in TFM_PREFERENCE:
                files = [n for n in lib_files if n.lower().split("/")[depth] == tfm]
                if files:
                    chosen = files
                    break
            if chosen:
                break
        if not chosen:
            print(f"  （{pid} 沒有 .NET Framework 可用的 DLL，略過——通常是框架內建）")
            continue
        for n in chosen:
            out = DEST / Path(n).name
            out.write_bytes(z.read(n))
            print(f"  -> {out.relative_to(ROOT)}")
    (DEST / "packages.json").write_text(json.dumps(seen, indent=2), encoding="utf-8")
    print("完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
