@echo off
cd /d "%~dp0"
py -m pip install -r requirements.txt pyinstaller || goto :fail
py build.py || goto :fail
echo.
echo Built dist\Launcher.exe - send this file to your friends.
pause
exit /b 0
:fail
echo Build failed, see the messages above.
pause
exit /b 1
