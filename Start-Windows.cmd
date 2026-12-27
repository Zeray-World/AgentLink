@echo off
setlocal
pushd "%~dp0" || exit /b 1
title AgentLink LAN
if exist ".venv\Scripts\python.exe" goto verify
echo AgentLink LAN - Creating a local Python environment.
for %%V in (3.12 3.13 3.14 3.11 3.10 3.9 3.8) do (
    py -%%V -c "import tkinter,struct;assert struct.calcsize('P')==8" >nul 2>nul
    if not errorlevel 1 (
        py -%%V -m venv .venv
        if not errorlevel 1 goto verify
    )
)
python -m venv .venv
if errorlevel 1 goto failed
:verify
".venv\Scripts\python.exe" -c "import sys,struct,tkinter; assert (3,8) <= sys.version_info[:2] <= (3,14) and struct.calcsize('P')==8" || goto failed
".venv\Scripts\python.exe" -c "import nacl.public,ifaddr,compat" >nul 2>nul
if not errorlevel 1 goto start
if exist "wheels\*.whl" goto offline
echo Installing the small LAN dependencies from PyPI ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --only-binary=:all: -r requirements.txt || goto failed
goto start
:offline
echo Installing from bundled Windows x64 wheels ...
".venv\Scripts\python.exe" -m pip install --no-index --disable-pip-version-check --find-links=wheels --only-binary=:all: -r requirements.txt || goto failed
:start
".venv\Scripts\python.exe" desktop.py
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo Check Python x64 with Tk and the error above. Use a fresh folder.
echo Python 3.12 is recommended. For older machines, see SKILL.md.
pause
popd
exit /b 1
