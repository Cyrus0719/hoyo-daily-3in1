@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "HoYoDaily.exe" (
  start "" "%~dp0HoYoDaily.exe"
  exit /b 0
)
set "HOYO_PANEL_PY="
if exist ".runtime\pythonw.exe" set "HOYO_PANEL_PY=%~dp0.runtime\pythonw.exe"
if not defined HOYO_PANEL_PY if exist ".runtime\python.exe" set "HOYO_PANEL_PY=%~dp0.runtime\python.exe"
if not defined HOYO_PANEL_PY if exist ".runtime" goto runtime_missing
if not defined HOYO_PANEL_PY if exist ".venv\Scripts\pythonw.exe" set "HOYO_PANEL_PY=%~dp0.venv\Scripts\pythonw.exe"
if not defined HOYO_PANEL_PY if exist ".venv\Scripts\python.exe" set "HOYO_PANEL_PY=%~dp0.venv\Scripts\python.exe"
if not defined HOYO_PANEL_PY goto runtime_missing
start "" "%HOYO_PANEL_PY%" "%~dp0config_center\api.py"
exit /b 0
:runtime_missing
echo [!] 未找到完整运行环境。普通用户请下载 Windows 安装包或免安装包，无需手动安装 Python。
echo [源码开发] 请先运行: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
pause
exit /b 1
