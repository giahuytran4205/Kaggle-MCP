@echo off
setlocal
where py.exe >nul 2>nul
if errorlevel 1 (
    python -I "%~dp0install.py" %*
) else (
    py -3 -I "%~dp0install.py" %*
)
set "INSTALL_EXIT=%ERRORLEVEL%"
if not "%INSTALL_EXIT%"=="0" echo Installation failed. See INSTALL.md for help.
if "%~1"=="" pause
exit /b %INSTALL_EXIT%
