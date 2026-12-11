@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Building albedo-pet (Pure GPU Direct2D + DirectComposition, zero WebView/Web)...
cargo build --release
if errorlevel 1 (
    echo Build failed!
    pause
    exit /b 1
)
echo.
echo Built: %~dp0target\release\albedo-pet.exe
echo Copy albedo-pet.exe + your character folder (manifest.json + assets/) anywhere to run!
pause
