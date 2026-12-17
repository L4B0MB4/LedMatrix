@echo off
rem Switch the LED clock's top-right icon on or off.
rem   led-icon.bat on / off / both / left / right / none / no face
rem Meant for HeadphoneDetector:
rem   hd run --no-preview --on-change "C:\path\to\LedMatrix\tools\led-icon.bat {state}"
rem Set LEDCLOCK_URL if the clock is not at http://k8host:8080
if "%LEDCLOCK_URL%"=="" set LEDCLOCK_URL=http://k8host:8080
curl -s -m 5 -X POST "%LEDCLOCK_URL%/icon" --data-raw "%*"
echo.
