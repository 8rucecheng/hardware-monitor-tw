@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  電腦硬體監控工具 - 安裝必要元件
echo ============================================
rem 實際執行一次確認版本，避免把 Microsoft Store 的空捷徑當成 Python
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul && set "PY=python"
if not defined PY (
  echo [錯誤] 找不到 Python 3.10 以上版本，請先到 https://www.python.org/downloads/ 安裝（勾選 Add to PATH）。
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo 建立虛擬環境 .venv ...
  %PY% -m venv .venv || exit /b 1
)
echo 安裝 Python 套件（psutil、pythonnet）...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || (
  echo 無法安裝全部套件，改為只安裝必要的 psutil（LibreHardwareMonitor 將無法使用）...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q "psutil>=6.0" || exit /b 1
)
if not exist "lib\lhm\LibreHardwareMonitorLib.dll" (
  echo 下載 LibreHardwareMonitor 元件（選用，失敗不影響主要功能）...
  ".venv\Scripts\python.exe" tools\fetch_lhm.py
)
echo.
echo 安裝完成。執行 start.bat 即可開啟監控。
exit /b 0
