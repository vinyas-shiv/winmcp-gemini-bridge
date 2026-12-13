@echo off
setlocal
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    start "" uv run --python 3.14 pythonw "%~dp0app.py"
    exit /b 0
)
where pythonw >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    start "" pythonw "%~dp0app.py"
    exit /b 0
)
python "%~dp0app.py"
