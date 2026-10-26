@echo off
rem Run mtg_custom_card.py with the bundled portable Python.
rem Usage:  run-custom-card.bat FRONT.png [options]     (same arguments as the script)
cd /d "%~dp0"
"_pyportable\python\python.exe" "mtg_custom_card.py" %*
