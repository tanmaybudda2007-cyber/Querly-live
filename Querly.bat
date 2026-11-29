@echo off
title Querly Live
cd /d "%~dp0"
rem Double-click this file to start Querly Live. It updates itself first.
set "PY="
python --version >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
  py -3 --version >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  echo Python was not found.
  echo Install Python 3.10 or newer from https://www.python.org/downloads/windows/
  echo and tick "Add python.exe to PATH" during the install, then double-click this again.
  pause
  exit /b 1
)
%PY% launcher.py %*
if errorlevel 1 pause
