@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0AC2EVO_Converter.exe" (
    start "" "%~dp0AC2EVO_Converter.exe" %*
    goto :eof
)

if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" -m ac2evo studio %*
    goto :eof
)

where pyw >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" pyw -m ac2evo studio %*
    goto :eof
)

start "" pythonw -m ac2evo studio %*
