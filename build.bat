@echo off
cd /d "%~dp0"
py -m pip install -r requirements.txt pyinstaller || goto :fail
py -m PyInstaller --noconfirm --onefile --noconsole --collect-data minecraft_launcher_lib --name Launcher --add-data "launcher_config.json;." launcher.py || goto :fail
echo.
echo Built dist\Launcher.exe - send this file to your friends.
pause
exit /b 0
:fail
echo Build failed, see the messages above.
pause
exit /b 1
