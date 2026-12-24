@echo off
chcp 65001 >nul
title Marron US Paper Trading Launcher
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0launcher.ps1" %*
if errorlevel 1 (
    echo.
    echo [ERROR] Launcher exited with code %errorlevel%.
    pause
)
