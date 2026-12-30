@echo off
rem THROW-AWAY prototype (#159): double-click to start the live page. 10 observing satellites, prepared pictures of 02:30 to 03:00 (simulated).
rem The first time, the pictures and the catalogue up to 02:30 (from ideal measurements; the page says so) are prepared: about 8 minutes (1.3 GB).
rem It goes on from the kept catalogue, and stops by itself 10 minutes after the last viewer. Ctrl+C saves and stops.
cd /d "%~dp0..\.."
set PY=python
set SET=outputs\live\pictures-10
if not exist %SET%\meta.json %PY% -B prototypes\live-two-satellites\pictures.py --out %SET% --satellites 10 --from 2.5 --hours 0.5 --workers 2 --events-only
if not exist outputs\live\prepared-10-2.5h.pkl %PY% -B prototypes\live-two-satellites\prepare.py --pictures %SET% --out outputs\live\prepared-10-2.5h.pkl
start "" /min cmd /c "timeout /t 8 >nul && start http://127.0.0.1:8765"
%PY% -B prototypes\live-two-satellites\server.py --pictures %SET% --prepared outputs\live\prepared-10-2.5h.pkl --state outputs\live\kept-10.pkl
pause
