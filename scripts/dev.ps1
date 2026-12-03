# Запуск для локальной разработки (Windows).
# GTK для WeasyPrint берётся из .tools/gtk3 (см. ADR-0012), ffmpeg — из пакета imageio-ffmpeg.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    throw "Нет .venv. Запустите scripts\setup-dev.ps1"
}

$gtkCandidates = @(
    (Join-Path $root ".tools\gtk3\bin"),
    (Join-Path $root ".tools\gtk3\`$_63_")
)
$gtk = $gtkCandidates | Where-Object { Test-Path (Join-Path $_ "libgobject-2.0-0.dll") } | Select-Object -First 1

if ($gtk) {
    $env:WEASYPRINT_DLL_DIRECTORIES = $gtk
    $env:FONTCONFIG_PATH = Join-Path $root ".tools\gtk3\etc\fonts"
    $env:PATH = "$gtk;$env:PATH"
} else {
    Write-Warning "GTK3 не найден: PDF-рендер упадёт. Запустите scripts\setup-dev.ps1"
}

$env:PYTHONPATH = $root
Write-Host "Сервис: http://127.0.0.1:8000/health"
Write-Host "PWA:    http://127.0.0.1:8000/pwa/demo?token=<TENANT_DEMO_PWA_TOKEN из .env>"

& ".venv\Scripts\python.exe" -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --reload
