@echo off
REM Envoie une notification de test (Discord / Telegram).
set "EBAYWATCH_NOPAUSE=1"
call "%~dp0run.bat" test-notify
echo.
pause
