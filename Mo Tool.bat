@echo off
setlocal
cd /d "%~dp0"
title Tool CapCut

set "PORT=3210"
set "STUDIO=%~dp0ai-video-studio"
set "STARTED_SERVER=0"

rem ---- 1. Kiem tra Python ----
set "PY="
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    where python.exe >nul 2>nul && set "PY=python.exe"
)
if not defined PY (
    echo [LOI] Khong tim thay Python. Hay cai Python hoac tao moi truong .venv truoc.
    goto :fail
)

rem ---- 2. May chu ban quyen (cong %PORT%) ----
rem port_owner: 0 = cong trong, 1 = may chu cua tool nay dang chay, 2 = chuong trinh khac chiem cong
call :port_owner
if errorlevel 2 (
    echo [LOI] Cong %PORT% dang bi chuong trinh khac chiem:
    call :port_show
    echo Tool can cong %PORT% de kiem tra key. Hay tat chuong trinh do roi mo lai.
    goto :fail
)
if errorlevel 1 (
    echo May chu ban quyen da chay san o cong %PORT%.
    goto :run_tool
)

where npm.cmd >nul 2>nul
if errorlevel 1 (
    echo [LOI] Khong tim thay Node.js / npm. Hay cai Node.js truoc.
    goto :fail
)
if not exist "%STUDIO%\.env.local" (
    echo [CANH BAO] Thieu file ai-video-studio\.env.local ^(DATABASE_URL^). Kiem tra key se khong chay duoc.
)
if not exist "%STUDIO%\node_modules\next" (
    echo Dang cai thu vien cho may chu ban quyen, lan dau se hoi lau...
    pushd "%STUDIO%"
    call npm.cmd install
    if errorlevel 1 (
        popd
        echo [LOI] Cai thu vien that bai.
        goto :fail
    )
    popd
)

echo Dang bat may chu ban quyen...
start "AI Video Studio server" /min /d "%STUDIO%" cmd /c npm.cmd run dev -- --hostname 127.0.0.1 --port %PORT%
set "STARTED_SERVER=1"

rem Cho toi da 90 giay den khi API tra loi duoc (lan goi dau cung de Next.js bien dich san).
powershell -NoProfile -Command ^
  "$u='http://127.0.0.1:%PORT%/api/license/validate';" ^
  "for($i=0;$i -lt 90;$i++){" ^
  "  try{ Invoke-WebRequest $u -UseBasicParsing -TimeoutSec 30 | Out-Null; exit 0 }" ^
  "  catch{ if($_.Exception.Response){ exit 0 } }" ^
  "  Start-Sleep 1 }" ^
  "exit 1"
if errorlevel 1 (
    echo [LOI] May chu ban quyen khong khoi dong duoc. Xem cua so "AI Video Studio server" dang thu nho.
    goto :fail
)
echo May chu ban quyen da san sang.

:run_tool
rem ---- 3. Mo tool ----
echo Dang mo tool CapCut...
"%PY%" -X utf8 -m capcut_tool.app
set "TOOL_EXIT=%errorlevel%"

call :stop_server

if not "%TOOL_EXIT%"=="0" (
    echo.
    echo [LOI] Tool dong do loi ^(ma %TOOL_EXIT%^). Hay chup man hinh cua so nay gui lai.
    pause
)
exit /b %TOOL_EXIT%

:fail
call :stop_server
echo.
pause
exit /b 1

rem ---- Ham phu ----
:port_owner
powershell -NoProfile -Command ^
  "$ids=Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique;" ^
  "if(-not $ids){ exit 0 }" ^
  "foreach($id in $ids){ $cl=(Get-CimInstance Win32_Process -Filter ('ProcessId='+$id)).CommandLine;" ^
  "  if($cl -and $cl.IndexOf($env:STUDIO.TrimEnd('\'),[StringComparison]::OrdinalIgnoreCase) -ge 0){ exit 1 } }" ^
  "exit 2"
exit /b %errorlevel%

:port_show
powershell -NoProfile -Command ^
  "Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { '   ' + (Get-CimInstance Win32_Process -Filter ('ProcessId='+$_)).CommandLine }"
exit /b 0

:stop_server
if not "%STARTED_SERVER%"=="1" exit /b 0
powershell -NoProfile -Command ^
  "Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { taskkill /T /F /PID $_ | Out-Null }"
set "STARTED_SERVER=0"
exit /b 0
