@echo off
rem Corridor Monitor: run the site on this computer at http://localhost:8000
rem (localhost:8000 is an authorised origin for the Google sign-in; see README).
cd /d "%~dp0"
where python >nul 2>nul && (set PY=python) || (set PY=py)
start "" http://localhost:8000
%PY% -m http.server 8000
