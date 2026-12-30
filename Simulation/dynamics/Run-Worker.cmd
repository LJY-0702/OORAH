@echo off
"%~dp0runtime\python.exe" -B "%~dp0dynamics\worker.py" %*
exit /b %ERRORLEVEL%
