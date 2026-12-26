# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 設定：產生資料夾版（one-dir）電腦硬體監控工具\電腦硬體監控工具.exe 與 _internal\
# 所有元件都是資料夾裡看得到的一般檔案，執行時不需要先解壓縮到暫存資料夾
# 建置方式：執行 build_exe.bat

datas = [
    ("web", "web"),            # 網頁介面
    ("lib/lhm", "lib/lhm"),    # LibreHardwareMonitor（選用功能）
    ("lib/pawnio", "lib/pawnio"),  # PawnIO 官方安裝檔（未修改，作者允許散布）：一鍵安裝時不需網路
]

a = Analysis(
    ["run_monitor.py"],
    pathex=["."],
    datas=datas,
    hiddenimports=[
        "monitor.providers.system", "monitor.providers.storage", "monitor.providers.nvidia",
        "monitor.providers.hwinfo", "monitor.providers.lhm", "monitor.providers.battery", "monitor.providers.hpwmi",
        "monitor.fancontrol", "monitor.pawnio",
        "pythonnet", "clr_loader",
    ],
    excludes=["tkinter", "unittest", "pydoc_data", "test", "PIL", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,   # 元件放在旁邊的 _internal 資料夾（見下方 COLLECT），不包進 exe
    name="電腦硬體監控工具",
    console=False,           # 不開命令視窗，在背景執行；要結束請按介面上的「結束程式」，再次雙擊 exe 會打開監控視窗
    icon="assets/app.ico",
    version="assets/version_info.txt",
    upx=False,
    uac_admin=False,         # 不在 manifest 強制提權：程式啟動時自行要求（UAC 選「否」仍可用一般權限執行，可在設定關閉）
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    upx=False,
    name="電腦硬體監控工具",
)
