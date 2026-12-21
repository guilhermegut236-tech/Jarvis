@echo off
rem Atalho de conveniencia: inicia o Jarvis sem janela de console.
setlocal
set "ROOT=%~dp0"
set "PYW=%ROOT%.venv\Scripts\pythonw.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Nao encontrei o ambiente Python em "%ROOT%.venv".
  echo Rode: py -3.12 -m venv .venv  e depois  .venv\Scripts\python -m pip install -r requirements.txt
  pause
  exit /b 1
)
if "%~1"=="" (
  set "JARVIS_NO_RELAUNCH=1"
  start "" "%PYW%" -m jarvis hud
  exit /b 0
)
"%PY%" -m jarvis %*
