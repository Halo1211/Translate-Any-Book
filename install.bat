@echo off
rem Translate Any Book (TAB) - Windows installer entry point.
rem Double-click this file to install TAB into this folder.
rem
rem This window starts ONE PowerShell process with -ExecutionPolicy Bypass so
rem that install.ps1 is allowed to run. That bypass applies only to this one
rem process; it does NOT change the computer's ExecutionPolicy setting.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
pause
