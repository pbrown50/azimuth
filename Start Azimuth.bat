@echo off
rem Azimuth launcher for Windows: finds Python 3.11+ and opens the setup page.
setlocal
title Azimuth
rem pushd (not cd) also works when this folder is on a network share (\\server\share\...).
pushd "%~dp0" || goto nofolder

set "SETUP=onboarding\onboard.py"
if not exist "%SETUP%" if exist "Azimuth\onboarding\onboard.py" set "SETUP=Azimuth\onboarding\onboard.py"
if not exist "%SETUP%" goto notextracted

set "PY="
call :try py -3.13
if not defined PY call :try py -3.12
if not defined PY call :try py -3.11
if not defined PY call :try py -3
if not defined PY call :try python
if not defined PY call :try python3
if not defined PY goto nopython

echo Starting Azimuth setup...
%PY% "%SETUP%" %*
if errorlevel 1 pause
popd
exit /b

:notextracted
echo.
echo  Azimuth's files aren't next to this launcher.
echo.
echo  If you opened it from inside the zip, Windows ran only this one file.
echo  1. Close this window.
echo  2. Right-click Azimuth-Local.zip and choose "Extract All...".
echo  3. Open the extracted Azimuth folder and double-click "Start Azimuth.bat".
echo.
pause
exit /b 1

:nofolder
echo  Couldn't open the folder this launcher is in. Copy the Azimuth folder somewhere
echo  you can open, such as Documents, and try again.
pause
exit /b 1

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
