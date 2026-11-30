@echo off
setlocal
if "%~1"=="" (
    start "" "%~dp0AI Eval Lab.exe"
    exit /b
)
title AI Eval Lab
"%~dp0runtime\python.exe" -B "%~dp0app\windows_launcher.py" %*
if errorlevel 1 pause
