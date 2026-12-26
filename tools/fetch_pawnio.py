"""下載 PawnIO 官方安裝檔到 lib/pawnio，供打包進 exe（一鍵安裝時不需要網路）。

- 只從官方 GitHub 發行頁（namazso/PawnIO.Setup）下載固定版本，核對官方公布的大小、SHA-256 與作者 namazso 的數位簽章；
  任何一項不符就刪除檔案並回傳錯誤。網址與雜湊值統一定義在 monitor/pawnio.py。
- PawnIO 作者允許散布「未修改」的安裝檔（https://github.com/namazso/PawnIO.Setup/issues/13），本腳本只下載、不修改、不執行。

執行方式：
    .venv\\Scripts\\python.exe tools\\fetch_pawnio.py
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from monitor import pawnio as P  # noqa: E402

DEST = ROOT / "lib" / "pawnio"
FILE = DEST / "PawnIO_setup.exe"

README = f"""PawnIO 官方安裝檔（未修改），供「電腦硬體監控工具」的一鍵安裝使用。

來源：{P.SETUP_URL}
大小：{P.SETUP_SIZE:,} bytes
SHA-256：{P.SETUP_SHA256}
數位簽章：namazso（CN=namazso.eu, O=namazso）
作者：namazso（https://pawnio.eu/）
散布許可：作者表示只要未經修改即可隨其他程式散布（https://github.com/namazso/PawnIO.Setup/issues/13）
安裝指令：PawnIO_setup.exe -install -silent（需要系統管理員權限）
"""


def ok_file(path: Path) -> bool:
    if not path.exists() or path.stat().st_size != P.SETUP_SIZE:
        return False
    return hashlib.sha256(path.read_bytes()).hexdigest() == P.SETUP_SHA256


def main() -> int:
    if ok_file(FILE):
        print(f"已存在且雜湊值正確：{FILE}")
        return 0
    DEST.mkdir(parents=True, exist_ok=True)
    print(f"下載 {P.SETUP_URL} …")
    req = urllib.request.Request(P.SETUP_URL, headers={"User-Agent": "hwmonitor-fetch/1.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    if len(data) != P.SETUP_SIZE or hashlib.sha256(data).hexdigest() != P.SETUP_SHA256:
        print("[錯誤] 下載的檔案與官方公布的大小／SHA-256 不符，已放棄。")
        return 1
    FILE.write_bytes(data)
    good, who = P.verify_signature(str(FILE))
    if not good:
        FILE.unlink(missing_ok=True)
        print(f"[錯誤] 數位簽章不正確（{who}），已刪除。")
        return 1
    (DEST / "README.txt").write_text(README, encoding="utf-8")
    print(f"完成：{FILE}（{P.SETUP_SIZE:,} bytes，SHA-256 與簽章 {who} 皆正確）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
