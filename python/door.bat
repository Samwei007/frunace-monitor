@echo off
rem Door debug launcher - avoids the Windows Store python stub
rem Usage: door.bat scan
rem        door.bat open  --slave 20 --dry-run
rem        door.bat close --slave 20 --yes
"C:\ProgramData\miniconda3\python.exe" "%~dp0door_debug.py" %*
