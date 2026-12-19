# Builds the engine into a folder, desktop\src-tauri\engine\entryloc-engine\ (entryloc-engine.exe + its files),
# which the installer ships and the Entryloc app starts by itself. A folder build runs as one process (a one-file
# build runs two, and stopping the first leaves the engine running) and starts faster.
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File D:\ca-ai\repo\packaging\build_engine.ps1
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$py = Join-Path $repo ".venv\Scripts\python.exe"
$out = Join-Path $repo "desktop\src-tauri\engine"
$work = Join-Path $repo "build\pyinstaller"
& $py -m PyInstaller --noconfirm --clean --onedir --noconsole --name entryloc-engine `
  --distpath $out --workpath $work --specpath $work `
  --paths (Join-Path $repo "src") `
  --collect-data ca_ai --collect-submodules ca_ai --collect-submodules uvicorn `
  --hidden-import openpyxl --collect-data tzdata `
  --add-data "$(Join-Path $repo 'docs\USER_GUIDE.md');docs" `
  (Join-Path $repo "packaging\engine_main.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
$dir = Join-Path $out "entryloc-engine"
"{0} files, {1:N1} MB in {2}" -f (Get-ChildItem $dir -Recurse -File).Count, ((Get-ChildItem $dir -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), $dir
