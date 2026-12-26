@echo off
rem Sets up the HOSS.TV recorder to run in the background. Double-click once. It starts with Windows after that.
setlocal
title HOSS.TV recorder
cd /d "%~dp0"
rem Where winget puts programs, as this window may be older than they are.
set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links"

call :findpython
if not defined PY (
  echo Installing Python. This can take a few minutes.
  winget install -e --id Python.Python.3.13 --accept-source-agreements --accept-package-agreements
  call :findpython
)
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo Installing ffmpeg. This can take a few minutes.
  winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
)
if not defined PY goto again
where ffmpeg >nul 2>nul
if errorlevel 1 goto again

rem Gets the newest recorder each time. Without internet, the one already here will do.
if not defined HOSS_NO_UPDATE curl -fsLo hoss_recorder.new https://raw.githubusercontent.com/hrrvxx/hosstv/main/recorder/hoss_recorder.py && move /y hoss_recorder.new hoss_recorder.py >nul
if not exist hoss_recorder.py (
  echo Couldn't download the recorder. Check the internet connection and try again.
  goto done
)
echo Setting up the recorder. This takes about half a minute.
%PY% hoss_recorder.py %*
goto done

:again
echo.
echo Close this window, then double-click this file again.
echo If you see this twice, take a picture of this window and ask Claude.
:done
echo.
pause
exit /b

rem Windows comes with a "python" that only opens the Store, so each one has to prove it runs.
:findpython
set "PY="
for /d %%d in ("%ProgramFiles%\Python3*" "%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%~d\python.exe" set PY="%%~d\python.exe"
python -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>nul
if not errorlevel 1 set "PY=python"
py -3 -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
exit /b
