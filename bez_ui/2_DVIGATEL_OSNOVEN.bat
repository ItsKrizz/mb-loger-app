@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set ROOT=%~dp0..\
if not exist "%ROOT%logove" mkdir "%ROOT%logove"
cd /d "%ROOT%logove"
set PY=
py -3-32 -c "1" >nul 2>&1 && set PY=py -3-32
if not defined PY python -c "1" >nul 2>&1 && set PY=python
if not defined PY (
  echo Няма Python. Инсталирай Python 3 32-bit от python.org
  pause
  exit /b
)
echo ДВИГАТЕЛ ОСНОВЕН (~11-12 записа/с): всичко - буст, гориво (дадено/искано/ограничено), VNT, рейл, аванс, MAF, T2, ламбди, предавка.
echo Ctrl+C за край.
echo.
%PY% "%ROOT%programa\mb_logger.py" --grupa turbo --avans --burzo
echo.
echo Готово. Логовете са в папка logove. Натисни клавиш за затваряне.
pause >nul
