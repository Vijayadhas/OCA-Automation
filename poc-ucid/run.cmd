@echo off
rem UCID Configurator POC - start on Windows. Double-click this file.
setlocal
title UCID Configurator POC
cd /d "%~dp0"

set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo [ERROR] Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/
  echo         and tick "Add python.exe to PATH" during setup. Then run this file again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating the Python environment ^(first start only^)...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Could not create the Python environment in "%~dp0.venv".
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -c "import openpyxl" >nul 2>&1
if errorlevel 1 (
  echo Installing openpyxl ^(first start only^)...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
  if errorlevel 1 (
    echo [ERROR] pip could not install openpyxl. Behind a company proxy, set it first, for example:
    echo         set HTTPS_PROXY=http://proxy.company.com:8080
    pause
    exit /b 1
  )
)

if not exist ".env" copy ".env.example" ".env" >nul

".venv\Scripts\python.exe" -m app
if errorlevel 1 pause
