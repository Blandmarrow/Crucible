@echo off
title Crucible

REM If arguments are passed (e.g. "Crucible.bat start" or "Crucible.bat --cli"),
REM run manage.ps1 directly in this console so scripted/CLI usage keeps working.
if not "%~1"=="" goto cli

REM Double-click: open the native Windows WPF launcher with no lingering CMD box.
start "" powershell.exe -STA -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0scripts\launcher.ps1"
exit /b 0

:cli
if /I "%~1"=="--cli" goto cli_menu
powershell -ExecutionPolicy Bypass -NoProfile -File "%~dp0manage.ps1" %*
if %ERRORLEVEL% neq 0 pause
exit /b %ERRORLEVEL%

:cli_menu
powershell -ExecutionPolicy Bypass -NoProfile -File "%~dp0manage.ps1"
if %ERRORLEVEL% neq 0 pause
exit /b %ERRORLEVEL%
