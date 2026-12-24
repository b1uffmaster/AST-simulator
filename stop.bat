@echo off
chcp 65001 >nul
title Stop Marron US Paper Trading
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0launcher.ps1" -Action stop
pause
