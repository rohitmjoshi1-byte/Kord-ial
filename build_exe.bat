@echo off
title Build Kord-ial.exe
echo Installing PyInstaller (if missing)...
python -m pip install --upgrade pyinstaller
echo Building Kord-ial.exe...
pyinstaller --onefile --clean --name "Kord-ial" --hidden-import updater --hidden-import uninstall_kordial kordial_launcher.py
echo Done! Your single executable is at: dist\Kord-ial.exe
echo To uninstall later: dist\Kord-ial.exe --uninstall
pause
