# Launch ChatWith Government Local Investigation App on Windows
param(
    [int]$Port = 8765,
    [switch]$NoBrowser
)
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot
$PyCmd = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
$PyArgs = @("scripts/chatwith_app.py", "--port", "$Port")
if (-not $NoBrowser) { $PyArgs += "--open" }
& $PyCmd @PyArgs
