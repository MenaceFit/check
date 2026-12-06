@echo off
REM Teste la connexion a eBay pour chaque pays.
set "EBAYWATCH_NOPAUSE=1"
call "%~dp0run.bat" doctor
echo.
pause
