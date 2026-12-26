@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  電腦硬體監控工具 - 打包成資料夾版
echo ============================================
if not exist ".venv\Scripts\python.exe" (
  call "%~dp0setup.bat"
  if errorlevel 1 exit /b 1
)
echo 安裝打包工具（PyInstaller、Pillow）...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements-build.txt || exit /b 1
if not exist "lib\lhm\LibreHardwareMonitorLib.dll" ".venv\Scripts\python.exe" tools\fetch_lhm.py
if not exist "lib\pawnio\PawnIO_setup.exe" ".venv\Scripts\python.exe" tools\fetch_pawnio.py || exit /b 1
".venv\Scripts\python.exe" tools\make_icon.py || exit /b 1
echo 打包中（約 1～2 分鐘）...
rem PyInstaller 會清空輸出資料夾，所以先輸出到 build\out，再同步到 dist 並保留 data（設定與記錄）
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --log-level WARN --distpath build\out hwmonitor.spec || exit /b 1
robocopy "build\out\電腦硬體監控工具" "dist\電腦硬體監控工具" /MIR /XD "%~dp0dist\電腦硬體監控工具\data" /R:2 /W:2 /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
  echo [錯誤] 無法更新 dist\電腦硬體監控工具，請先結束正在執行的程式再打包一次。
  exit /b 1
)
echo.
echo 完成：dist\電腦硬體監控工具\電腦硬體監控工具.exe（請複製整個資料夾）
exit /b 0
