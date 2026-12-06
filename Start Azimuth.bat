@echo off
rem Azimuth launcher for Windows: finds Python 3.11+ and opens the setup page.
setlocal
title Azimuth
cd /d "%~dp0"

set "PY="
call :try py -3.13
if not defined PY call :try py -3.12
if not defined PY call :try py -3.11
if not defined PY call :try py -3
if not defined PY call :try python
if not defined PY call :try python3
if not defined PY goto nopython

echo Starting Azimuth setup...
%PY% "onboarding\onboard.py" %*
if errorlevel 1 pause
exit /b

:try
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=%*"
exit /b 0

:nopython
echo.
echo  Azimuth needs Python 3.11 or newer, and it isn't installed on this computer.
echo.
where winget >nul 2>&1
if errorlevel 1 goto manual
choice /c YN /m " Install Python 3.12 now (free, from the Windows package manager)"
if errorlevel 2 goto manual
winget install --id Python.Python.3.12 -e --source winget --scope user --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto wingetfailed
echo.
echo  Python is installed. Close this window, then double-click "Start Azimuth.bat" again.
pause
exit /b 0

:wingetfailed
echo.
echo  The automatic install didn't finish. Install Python by hand instead:
:manual
echo  1. Download Python from https://www.python.org/downloads/
echo  2. In the installer, tick "Add python.exe to PATH".
echo  3. Double-click "Start Azimuth.bat" again.
start "" "https://www.python.org/downloads/"
pause
exit /b 1
