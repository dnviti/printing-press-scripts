@echo off
rem Run mtg_deck_images.py with the bundled portable Python.
rem Usage:  run-mtg.bat DECK.txt [options]     (same arguments as the script)
cd /d "%~dp0"
"_pyportable\python\python.exe" "mtg_deck_images.py" %*
