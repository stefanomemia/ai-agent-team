<#
.SYNOPSIS
  Install / refresh the agent team into DeepSeek Harness. Safe to re-run.
  1. Builds harness/out from team.json + harness/team-prompt.md
  2. Installs the "Agent Team" preset into ~/.dsh/.agent-presets/agent-team
  3. Installs harness/settings.yaml (free model routes) into ~/.dsh/settings.yaml (backs up the old one)
  4. Extracts the harness runtime for the headless CLI to %USERPROFILE%\.agent-team\dsh-runtime
     (the packaged app.asar cannot boot the CLI's profiles directly)
.PARAMETER SkipSettings  Keep the current ~/.dsh/settings.yaml (use after editing models in the Harness UI).
#>
[CmdletBinding()]
param([switch]$SkipSettings, [switch]$RefreshRuntime)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$dshHome = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
$harness = Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness'
# Outside AppData: Microsoft Store Python (used by video-agent) virtualizes AppData\Local and can't see it.
$runtime = Join-Path $env:USERPROFILE '.agent-team\dsh-runtime'

$py = (Get-Command py -ErrorAction SilentlyContinue).Source
$pyArgs = @('-3')
if (-not $py) { $py = (Get-Command python -ErrorAction Stop).Source; $pyArgs = @() }

& $py @pyArgs -I (Join-Path $root 'harness\build.py')
if ($LASTEXITCODE) { throw 'build.py failed' }

$presetDst = Join-Path $dshHome '.agent-presets\agent-team'
New-Item -ItemType Directory -Force $presetDst | Out-Null
Copy-Item (Join-Path $root 'harness\out\preset\agent-team\*') $presetDst -Force
Write-Host "preset  -> $presetDst"

if (-not $SkipSettings) {
    $settings = Join-Path $dshHome 'settings.yaml'
    if (Test-Path $settings) { Copy-Item $settings "$settings.bak-$(Get-Date -Format yyyyMMdd-HHmmss)" }
    Copy-Item (Join-Path $root 'harness\settings.yaml') $settings -Force
    Write-Host "settings-> $settings (backup kept next to it)"
}

$version = (Get-Item (Join-Path $harness 'resources\app.asar')).LastWriteTimeUtc.Ticks
$stamp = Join-Path $runtime '.asar-stamp'
if ($RefreshRuntime -or -not (Test-Path $stamp) -or (Get-Content $stamp) -ne "$version") {
    if (Test-Path $runtime) { Remove-Item -Recurse -Force $runtime }
    & $py @pyArgs -I (Join-Path $root 'tools\asar_extract.py') (Join-Path $harness 'resources\app.asar') extract $runtime '/dsh/'
    robocopy (Join-Path $harness 'resources\app.asar.unpacked\dsh') (Join-Path $runtime 'dsh') /E /NFL /NDL /NJH /NJS | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }
    Set-Content $stamp "$version"
    Write-Host "runtime -> $runtime"
}
Write-Host 'Done. Restart DeepSeek Harness, then pick "Agent Team" mode for a new session.'
