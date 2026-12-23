@echo off
cd /d "%~dp0\.."
where py >nul 2>nul
if %errorlevel%==0 (
  py -3.12 scripts\chatwith_app.py --open %*
) else (
  python scripts\chatwith_app.py --open %*
)
