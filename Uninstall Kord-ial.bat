@echo off
title Uninstall Kord-ial
if exist "%~dp0Kord-ial.exe" (
  "%~dp0Kord-ial.exe" --uninstall
) else (
  python "%~dp0uninstall_kordial.py"
)
