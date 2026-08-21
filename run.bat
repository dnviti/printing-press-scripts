@echo off
rem Run create_photo_pages.py with the bundled portable Python.
rem Usage:  run.bat [INPUT_FOLDER] [options]     (same arguments as the script)
cd /d "%~dp0"
"_pyportable\python\python.exe" "create_photo_pages.py" %*
