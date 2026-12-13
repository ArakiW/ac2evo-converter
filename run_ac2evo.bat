@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0AC2EVO_Converter.exe" (
    start "" "%~dp0AC2EVO_Converter.exe" %*
    goto :eof
)

where pyw >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" pyw -m ac2evo gui %*
    goto :eof
)

start "" pythonw -m ac2evo gui %*
