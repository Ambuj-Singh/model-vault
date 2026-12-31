@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pyinstaller.exe" (
  call install.bat || exit /b 1
)
".venv\Scripts\pyinstaller.exe" --noconfirm packaging\model_vault.spec

