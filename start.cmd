@echo off
setlocal
cd /d "%~dp0"
where py.exe >nul 2>nul
if errorlevel 1 goto python
py -3 -I -X utf8 studio.py
goto end
:python
python -I -X utf8 studio.py
:end
if errorlevel 1 (
  echo Check Python 3 and README.md
  pause
)
