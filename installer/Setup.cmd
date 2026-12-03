@echo off
setlocal
cd /d "%~dp0"
title OCA Automation Setup

rem Windows runs a .cmd opened inside a zip from a temporary copy that holds only some files.
echo "%~dp0" | findstr /I /C:"AppData" | findstr /I /C:"Temp" | findstr /I /C:".zip" >nul
if not errorlevel 1 (
  echo [ERROR] This was started from inside a zip file, so most of its files are missing.
  echo Close this window. Right-click the zip, choose "Extract All", then open the extracted folder
  echo and double-click %~nx0 there. If the zip holds another zip, extract that one too.
  echo.
  pause
  exit /b 1
)

if not exist "%~dp0installer\Setup.ps1" (
  echo [ERROR] installer\Setup.ps1 was not found next to Setup.cmd.
  echo Right-click the downloaded zip, choose "Extract All", then run Setup.cmd from the extracted folder.
  pause
  exit /b 1
)

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer\Setup.ps1" %*
set "SETUP_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %SETUP_EXIT%
