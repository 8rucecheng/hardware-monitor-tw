"""產生可以帶到其他電腦的原始碼壓縮檔：dist\\電腦硬體監控工具_原始碼.zip。

只放執行需要的檔案；不含 .venv（虛擬環境不能搬到別台電腦）、data（個人設定）與 PawnIO 安裝檔。
執行方式：
    .venv\\Scripts\\python.exe tools\\make_source_zip.py
"""
from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "電腦硬體監控工具"
FILES = ["start.bat", "start-admin.bat", "setup.bat", "run_monitor.py", "requirements.txt", "README.md", "LICENSE", "tools/fetch_lhm.py"]
FOLDERS = ["monitor", "web", "lib/lhm"]


def main() -> None:
    paths = [ROOT / f for f in FILES]
    for d in FOLDERS:
        paths += [p for p in sorted((ROOT / d).rglob("*")) if p.is_file() and "__pycache__" not in p.parts]
    out = ROOT / "dist" / f"{NAME}_原始碼.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            z.write(p, f"{NAME}/{p.relative_to(ROOT).as_posix()}")
    print(f"完成：{out}（{len(paths)} 個檔案，{out.stat().st_size / 1e6:.1f} MB）")


if __name__ == "__main__":
    main()
