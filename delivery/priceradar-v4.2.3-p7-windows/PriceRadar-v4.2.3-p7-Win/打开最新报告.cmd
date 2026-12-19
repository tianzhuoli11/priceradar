@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0runtime\tools\launch.ps1" -Action open-latest
