# Wrapper for background Blender builds with the asset-3d-pipeline skill.
# Locates blender.exe, resolves the skill's finish.py, runs build + render/export.
#
# Usage examples:
#   .\run-build.ps1 -BuildScript .\build-model.py -Out .\work\look01 -Preview
#   .\run-build.ps1 -BuildScript .\build-model.py -Out .\out\model-v01
#   .\run-build.ps1 -BlendFile .\source.blend -Collection "Model" -Out .\out\part-v01 -Views front,right -Formats glb,png
param(
    [string]$BuildScript,                 # build .py defining build(); omit when using -BlendFile
    [string]$BlendFile,                   # existing .blend to export a collection from
    [string]$Collection = "Model",
    [Parameter(Mandatory)][string]$Out,   # path prefix without extension
    [string]$Formats = "blend,glb,png",
    [string]$Views = "hero",
    [int]$Size = 1200,
    [int]$Samples = 24,
    [switch]$Preview                      # shortcut: 448 px, 4 samples, png only
)
$ErrorActionPreference = "Stop"

# locate blender.exe: known install paths first, then PATH
$candidates = @(
    "$env:ProgramFiles\Blender Foundation\Blender 4.5\blender.exe",
    "D:\ProgramFiles\Blender\blender.exe"
) | Where-Object { Test-Path $_ }
if (-not $candidates) { $candidates = @(where.exe blender 2>$null) }
if (-not $candidates) { throw "blender.exe not found; pass -Blender explicitly" }
$Blender = @($candidates)[0]

# skill scripts dir = ..\scripts relative to this file
$Finish = Join-Path $PSScriptRoot "finish.py"
if (-not (Test-Path $Finish)) { throw "finish.py not found next to run-build.ps1" }

if ($Preview) { $Size = 448; $Samples = 4; $Formats = "png" }

$common = @("--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1")
$finishArgs = @("--python", $Finish, "--", "--out", $Out, "--formats", $Formats,
                "--views", ($Views -split ","), "--size", $Size, "--samples", $Samples)

if ($BlendFile) {
    & $Blender @common $BlendFile @finishArgs
} else {
    if (-not $BuildScript) { throw "provide -BuildScript or -BlendFile" }
    & $Blender @common --python $BuildScript @finishArgs
}
exit $LASTEXITCODE
