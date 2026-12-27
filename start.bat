@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PORT=8770"

call :find_python
if not defined PY_CMD (
  echo [minepack] 未找到可用的 Python 3.9+（PATH 中的 python 可能是应用商店占位符）。
  echo 请安装 Python，或设置环境变量 PYTHON 指向 python.exe 完整路径。
  pause
  exit /b 1
)

echo [minepack] 使用 Python: %PY_CMD%
echo [minepack] 启动中... http://127.0.0.1:%PORT%
start "" http://127.0.0.1:%PORT%/
%PY_CMD% server.py %PORT%
pause
exit /b %errorlevel%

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
