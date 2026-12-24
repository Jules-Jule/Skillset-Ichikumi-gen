@echo off
chcp 65001 > nul
cd /d "%~dp0"
python ichikumi_ui.py
if errorlevel 1 pause