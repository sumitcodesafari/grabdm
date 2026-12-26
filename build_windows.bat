@echo off
cd /d "%~dp0"
pip install -U -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name GrabDM --icon icon.ico --add-data "icon.png;." --collect-all yt_dlp --collect-all yt_dlp_ejs app.py
pause
