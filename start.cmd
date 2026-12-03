@echo off
cd /d "%~dp0"
if not exist "Gemini Enterprise Gateway.vbs" (
  echo Run install.cmd first.
  pause
  exit /b 1
)
start "" wscript.exe "%~dp0Gemini Enterprise Gateway.vbs"
