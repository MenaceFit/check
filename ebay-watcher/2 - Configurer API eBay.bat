@echo off
REM Configure les cles de l'API officielle eBay (a faire une fois).
set "EBAYWATCH_NOPAUSE=1"
call "%~dp0run.bat" setup-api
echo.
pause
