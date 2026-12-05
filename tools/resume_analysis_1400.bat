@echo off
setlocal
cd /d "C:\10_Projekte\Code\HarmonicPlaylistGenerator_V2_0"
echo [%date% %time%] Scheduled resume starting for D:\Sammlung_Musik >> "logs\scheduled_resume.log"
"C:\10_Projekte\Code\HarmonicPlaylistGenerator_V2_0\venv312\Scripts\python.exe" main.py --prepare-library "D:\Sammlung_Musik" --exit-when-done >>"logs\scheduled_resume.log" 2>&1
echo [%date% %time%] Scheduled resume exited with code %errorlevel% >> "logs\scheduled_resume.log"
endlocal
