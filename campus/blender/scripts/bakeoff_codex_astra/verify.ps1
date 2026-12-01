param(
    [string]$Blender = 'D:\productivity\blender.exe',
    [string]$Python = 'D:\AI\ComfyUI_windows_portable-G313\python_embeded\python.exe',
    [switch]$Build
)
$ErrorActionPreference = 'Stop'
$rootDir = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$outDir = Join-Path $rootDir 'references\bakeoff_char01\codex_astra'
$scratchDir = Join-Path $outDir 'work'
New-Item -ItemType Directory -Path $scratchDir,(Join-Path $outDir 'self_verify') -Force | Out-Null
$env:TEMP = $scratchDir
$env:TMP = $scratchDir
$env:BLENDER_USER_RESOURCES = $scratchDir
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:OPENBLAS_NUM_THREADS = '1'
function Run-BlenderFile([string]$scriptName) {
    & $Blender -b -t 5 --factory-startup --disable-autoexec --python-exit-code 11 --python (Join-Path $PSScriptRoot $scriptName)
    if ($LASTEXITCODE -ne 0) { throw "$scriptName failed ($LASTEXITCODE)" }
}
function Run-PythonFile([string]$scriptName) {
    & $Python -B (Join-Path $PSScriptRoot $scriptName)
    if ($LASTEXITCODE -ne 0) { throw "$scriptName failed ($LASTEXITCODE)" }
}
if ($Build) { Run-BlenderFile 'build.py' }
Run-PythonFile 'audit.py'
Run-BlenderFile 'contacts.py'
Run-BlenderFile 'clearance.py'
Run-BlenderFile 'render.py'
Run-PythonFile 'sheets.py'
& (Join-Path $PSScriptRoot 'engine.ps1')
if ($LASTEXITCODE -ne 0) { throw "Godot check failed ($LASTEXITCODE)" }
Run-PythonFile 'report.py'
