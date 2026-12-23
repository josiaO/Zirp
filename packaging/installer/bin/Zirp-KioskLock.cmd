@echo off
rem Double-click me. Locks an Android payment kiosk to the Zirp Kiosk app, step by step.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Zirp-KioskLock.ps1" %*
