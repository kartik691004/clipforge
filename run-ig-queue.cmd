@echo off
rem Publish whatever Instagram Reels have fallen due. Task Scheduler calls this.
cd /d "%~dp0."
set "PATH=%~dp0.tools\ffmpeg\bin;%PATH%"
".venv\Scripts\python.exe" -m studio ig --due >> "storage\shorts\ig-queue.log" 2>&1
