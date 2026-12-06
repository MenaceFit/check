@echo off
REM Verifie toute la chaine sur ce PC, sans Internet.
set "EBAYWATCH_NOPAUSE=1"
call "%~dp0run.bat" selftest
echo.
pause
