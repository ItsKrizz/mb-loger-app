@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set ROOT=%~dp0
if not exist "%ROOT%logove" mkdir "%ROOT%logove"
set PY=
py -3-32 -c "1" >nul 2>&1 && set PY=py -3-32
if not defined PY python -c "1" >nul 2>&1 && set PY=python
if not defined PY (
  echo Няма Python. Инсталирай Python 3 32-bit от python.org
  pause
  exit /b
)
title MB Логер
echo MB ЛОГЕР - отваря се в браузъра (адресът се показва долу).
echo Не затваряй този прозорец, докато записваш. Затварянето спира записа.
echo.
%PY% "%ROOT%programa\ui\server.py"
echo.
echo Край. Натисни клавиш за затваряне.
pause >nul
