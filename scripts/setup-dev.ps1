# Первичная настройка окружения разработчика (Windows, PowerShell).
# Ставит зависимости в .venv и распаковывает портативный GTK3 для WeasyPrint.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Создаю .venv..."
    python -m venv .venv
}

Write-Host "Ставлю зависимости (pyproject.toml)..."
& ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip

$requirements = Join-Path $env:TEMP "voice-to-doc-dev-requirements.txt"
& ".venv\Scripts\python.exe" -c @"
import pathlib, tomllib
data = tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))
lines = data['project']['dependencies'] + data['project']['optional-dependencies']['dev']
pathlib.Path(r'$requirements').write_text('\n'.join(lines), encoding='utf-8')
"@
& ".venv\Scripts\python.exe" -m pip install --quiet -r $requirements

$gtkDir = Join-Path $root ".tools\gtk3"
$gtkBin = Join-Path $gtkDir "`$_63_"
$gtkBinAlt = Join-Path $gtkDir "bin"

if ((Test-Path (Join-Path $gtkBin "libgobject-2.0-0.dll")) -or (Test-Path (Join-Path $gtkBinAlt "libgobject-2.0-0.dll"))) {
    Write-Host "GTK3 уже распакован."
} else {
    Write-Host "Скачиваю GTK3 runtime (~49 МБ)..."
    New-Item -ItemType Directory -Force -Path $gtkDir | Out-Null
    $installer = Join-Path $root ".tools\gtk3-runtime.exe"
    $url = "https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer/releases/download/2022-01-04/gtk3-runtime-3.24.31-2022-01-04-ts-win64.exe"
    & ".venv\Scripts\python.exe" -c "import urllib.request; urllib.request.urlretrieve('$url', r'$installer')"

    $sevenZip = @("C:\Program Files\7-Zip\7z.exe", "C:\Program Files (x86)\7-Zip\7z.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($sevenZip) {
        & $sevenZip x $installer "-o$gtkDir" -y | Out-Null
        Write-Host "GTK3 распакован в .tools\gtk3"
    } else {
        Write-Warning "7-Zip не найден. Распакуйте $installer в $gtkDir вручную (7-Zip/WinRAR)."
    }
}

Write-Host ""
Write-Host "Готово. Дальше:"
Write-Host "  1) скопируйте .env.example в .env и заполните NEXARA_API_KEY, LLM_API_KEY, SESSION_SECRET, TENANT_DEMO_PWA_TOKEN"
Write-Host "  2) запустите scripts\dev.ps1"
Write-Host "  3) тесты: .venv\Scripts\python.exe -m pytest"
