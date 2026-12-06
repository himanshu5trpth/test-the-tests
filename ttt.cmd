@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
python "%SCRIPT_DIR%test-the-tests\scripts\ttt.py" %*
exit /b %ERRORLEVEL%
