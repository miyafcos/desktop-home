@echo off
rem Move the shared (Public) desktop shortcuts into the user's Desktop\9_... folder. Needs admin (UAC prompt).
powershell -NoProfile -Command "Start-Process '%LOCALAPPDATA%\Programs\Python\Python312\python.exe' -ArgumentList '-X','utf8','%~dp0move_public_icons.py' -Verb RunAs"
