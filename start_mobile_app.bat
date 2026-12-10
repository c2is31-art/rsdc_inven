@echo off
cd /d "D:\app\inven program"
set "PYTHONPATH=D:\app\inven program"

echo ============================================================
echo   RSDC Mobile SPA (rsdc_inven FastAPI) - Port 8502
echo ============================================================

set "PYTHON_EXE=C:\Users\MEGA\AppData\Local\Python\pythoncore-3.14-64\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"

for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8502 " ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a > nul 2>&1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%PYTHON_EXE%' -ArgumentList '-m','uvicorn','app.main:app','--app-dir','.','--host','0.0.0.0','--port','8502' -WorkingDirectory 'D:\app\inven program' -WindowStyle Hidden"

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ok = $false; for ($i=0; $i -lt 20; $i++) { Start-Sleep -Milliseconds 500; try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8502/api/health' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { $ok = $true; break } } catch {} }; if ($ok) { Write-Host '[OK] rsdc_inven Mobile SPA running at http://localhost:8502 (HTTP 200)' -ForegroundColor Green } else { Write-Host '[WARN] Healthcheck pending...' -ForegroundColor Yellow }"

if "%~1"=="" pause
