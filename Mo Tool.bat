@echo off
setlocal
cd /d "%~dp0"
title Tool CapCut

set "PY="
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    where python.exe >nul 2>nul && set "PY=python.exe"
)
if not defined PY (
    echo [LOI] Khong tim thay Python. Hay cai Python hoac tao moi truong .venv truoc.
    pause
    exit /b 1
)

echo Dang mo tool CapCut...
"%PY%" -X utf8 -m capcut_tool.app
if errorlevel 1 (
    echo.
    echo [LOI] Tool dong do loi. Hay chup man hinh cua so nay gui lai.
    pause
)
