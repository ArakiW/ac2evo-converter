@echo off

setlocal
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
set "STAMP=.venv\requirements.installed.txt"
set "VERSION_CHECK=import sys; sys.exit(sys.version_info < (3, 10))"

rem 1. Create the virtual environment if it is missing
if exist "%VENV_PY%" goto activate

set "BASE_PY=py -3"
%BASE_PY% -c "%VERSION_CHECK%" >nul 2>nul
if not errorlevel 1 goto create
set "BASE_PY=python"
%BASE_PY% -c "%VERSION_CHECK%" >nul 2>nul
if not errorlevel 1 goto create
echo ERROR: Python 3.10 or newer was not found.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
goto fail

:create
echo Creating virtual environment in .venv ...
%BASE_PY% -m venv .venv
if errorlevel 1 (
    echo ERROR: Could not create the virtual environment.
    goto fail
)

rem 2. Activate it
:activate
call ".venv\Scripts\activate.bat"

rem 3. Install packages only if requirements.txt changed since the last successful install
fc /b requirements.txt "%STAMP%" >nul 2>nul
if not errorlevel 1 goto launch
echo Installing packages ...
python -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo ERROR: Package installation failed.
    echo If this keeps happening, delete the .venv folder and run this script again.
    goto fail
)
copy /y requirements.txt "%STAMP%" >nul

rem 4. Launch the app
:launch
echo Launching ac2evo Studio ...
python -m ac2evo studio %*
if not "%errorlevel%"=="0" (
    echo ERROR: ac2evo Studio exited with an error. See the messages above.
    goto fail
)
exit /b 0

:fail
pause
exit /b 1
