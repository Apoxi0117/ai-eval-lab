@echo off
setlocal
title AI Eval Lab
"%~dp0runtime\python.exe" -B "%~dp0app\windows_launcher.py" %*
if errorlevel 1 pause
