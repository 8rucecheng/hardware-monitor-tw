@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Lib\site-packages\psutil\__init__.py" (
  echo 第一次執行，正在安裝必要元件...
  call "%~dp0setup.bat"
  if errorlevel 1 (
    pause
    exit /b 1
  )
)
rem 以 pythonw 啟動：程式在背景執行、不留命令視窗；要結束請按「資料來源與設定」頁的「結束程式」
echo 以系統管理員身分啟動（Windows 會跳出 UAC 確認視窗）...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Start-Process -FilePath '%~dp0.venv\Scripts\pythonw.exe' -ArgumentList '-m','monitor' -WorkingDirectory '%~dp0.' -Verb RunAs -ErrorAction Stop } catch { exit 1 }"
if errorlevel 1 (
  echo 未取得系統管理員權限，程式沒有啟動。要以一般權限執行請改用 start.bat。
  pause
  exit /b 1
)
