param([string]$Godot = 'D:\productivity\godot\Godot_v4.7.1-stable_win64_console.exe',[switch]$Baseline)
$ErrorActionPreference = 'Stop'
$rootDir = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$outDir = Join-Path $rootDir 'references\bakeoff_char01\codex_astra'
$engineDir = Join-Path $outDir 'work\engine'
$scriptsDir = Join-Path $engineDir 'scripts'
$userDir = Join-Path $outDir 'work\engine_user'
New-Item -ItemType Directory -Path $scriptsDir,$userDir -Force | Out-Null
$env:APPDATA = $userDir
$env:LOCALAPPDATA = $userDir
$env:TEMP = $userDir
$env:TMP = $userDir
$copyNames = 'player_avatar.gd','ambient_actor.gd','aaa_ik_modifier.gd'
foreach ($n in $copyNames) {
    Copy-Item -LiteralPath (Join-Path $rootDir "godot\scripts\$n") -Destination $scriptsDir -Force
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'engine_check.gd') -Destination $engineDir -Force
@'
config_version=5
[application]
config/name="Character 01 isolated verification"
[display]
window/size/viewport_width=540
window/size/viewport_height=640
[rendering]
renderer/rendering_method="forward_plus"
'@ | Set-Content -Encoding ascii -LiteralPath (Join-Path $engineDir 'project.godot')
$importLog = Join-Path $engineDir 'import.log'
& $Godot --headless --path $engineDir --editor --import --log-file $importLog
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$runtimeLog = Join-Path $engineDir 'runtime.log'
$asset = Join-Path $outDir 'hero_female_b_codex_astra.glb'
$report = Join-Path $outDir 'self_verify\godot.json'
if ($Baseline) {
    $asset = Join-Path $rootDir 'godot\assets\hero_female_b.glb'
    $report = Join-Path $engineDir 'baseline.json'
}
& $Godot --headless --path $engineDir --script 'res://engine_check.gd' --log-file $runtimeLog -- $asset $report
exit $LASTEXITCODE
