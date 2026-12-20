@echo off
cd /d "%~dp0"
python -B -X utf8 room.py --port 8800 --open --db "%~dp0shine-local.sqlite"
if errorlevel 1 pause
