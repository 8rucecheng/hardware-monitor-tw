@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 檢查 psutil 而不只是 .venv：上次安裝到一半失敗時會重新安裝
if not exist ".venv\Lib\site-packages\psutil\__init__.py" (
  echo 第一次執行，正在安裝必要元件...
  call "%~dp0setup.bat"
  if errorlevel 1 (
    pause
    exit /b 1
  )
)
title 電腦硬體監控工具
rem --background：啟動後交給 pythonw 在背景執行，這個視窗會自動關閉
".venv\Scripts\python.exe" -m monitor --background %*
if errorlevel 1 pause
