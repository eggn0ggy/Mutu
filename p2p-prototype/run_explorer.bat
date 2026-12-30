@echo off
cd /d %~dp0
start "Mutu explorer" python explorer.py
timeout /t 2 /nobreak >nul
start explorer.html
echo Explorer generator running in a separate window.
echo Close that window to stop updates.
echo Browser page refreshes every 5 seconds.
