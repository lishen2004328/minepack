@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

call :find_python
if not defined PY_CMD (
  echo [minepack] 未找到可用的 Python 3.9+。
  pause
  exit /b 1
)

set "PYW="
for /f "usebackq delims=" %%W in (`%PY_CMD% -c "import sys, pathlib; p=pathlib.Path(sys.executable).with_name('pythonw.exe'); print(p if p.exists() else '')" 2^>nul`) do set "PYW=%%W"

rem 静默启动：不弹窗口、不抢前台，只在托盘驻留；双击托盘图标才打开界面
if defined PYW (
  start "" /min "%PYW%" desktop.py --hidden
) else (
  start "" /min %PY_CMD% desktop.py --hidden
)
exit /b 0

:find_python
set "PY_CMD="
if defined PYTHON (
  "%PYTHON%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,9) else 1)" >nul 2>&1
  if not errorlevel 1 (
    set PY_CMD="%PYTHON%"
    exit /b 0
  )
)
for %%C in (python python3.12 python3 "py -3") do (
  %%~C -c "import sys; raise SystemExit(0 if sys.version_info >= (3,9) else 1)" >nul 2>&1
  if not errorlevel 1 (
    set PY_CMD=%%~C
    exit /b 0
  )
)
for /f "delims=" %%P in ('uv python find 3.12 2^>nul') do (
  "%%P" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,9) else 1)" >nul 2>&1
  if not errorlevel 1 (
    set PY_CMD="%%P"
    exit /b 0
  )
)
for /f "delims=" %%P in ('uv python find 2^>nul') do (
  "%%P" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,9) else 1)" >nul 2>&1
  if not errorlevel 1 (
    set PY_CMD="%%P"
    exit /b 0
  )
)
exit /b 1
