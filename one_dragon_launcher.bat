@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0OneDragon-ref"
if not exist "src\zzz_od\gui\app.py" (
  echo [!] OneDragon 尚未安装完整，请在配置中心「工具」页下载安装。
  pause
  exit /b 1
)
set "PYTHONPATH=%CD%\src"
if exist ".hoyo-runtime\python\pythonw.exe" (
  start "" ".hoyo-runtime\python\pythonw.exe" "src\zzz_od\gui\app.py"
) else if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" "src\zzz_od\gui\app.py"
) else if exist ".env\python\pythonw.exe" (
  start "" ".env\python\pythonw.exe" "src\zzz_od\gui\app.py"
) else (
  echo [!] 未找到 OneDragon 运行时，请使用上游含 Runtime 的完整包完成安装。
  pause
  exit /b 1
)
