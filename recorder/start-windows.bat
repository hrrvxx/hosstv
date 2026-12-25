@echo off
rem Sets up and starts the HOSS.TV recorder. Double-click to run. Leave the window open.
setlocal
cd /d "%~dp0"

where py >nul 2>nul || where python >nul 2>nul || winget install -e --id Python.Python.3.13 --accept-source-agreements --accept-package-agreements
where ffmpeg >nul 2>nul || winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements

if not exist hoss_recorder.py curl -fLo hoss_recorder.py https://raw.githubusercontent.com/hrrvxx/hosstv/main/recorder/hoss_recorder.py

where ffmpeg >nul 2>nul || goto again
where py >nul 2>nul && (py -3 hoss_recorder.py %* & goto done)
where python >nul 2>nul && (python hoss_recorder.py %* & goto done)

:again
echo.
echo Python and ffmpeg are installed. Close this window, then double-click this file again.
:done
pause
