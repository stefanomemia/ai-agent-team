<#
.SYNOPSIS
  Run one task through the agent team headlessly (DeepSeek Harness CLI, no GUI).
.EXAMPLE
  .\run-team.ps1 "Write fizzbuzz.py with tests, then have Claude review it"
  .\run-team.ps1 -Workspace C:\path\to\project -Json "task"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position = 0)][string]$Task,
    [string]$Workspace,
    [ValidateSet('read-only', 'workspace-write', 'danger-full-access')][string]$Permission = 'workspace-write',
    [switch]$Json
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Workspace) { $Workspace = Join-Path $root 'workspace' }

$node = Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\resources\runtime\node\node.exe'
$bin = Join-Path $env:USERPROFILE '.agent-team\dsh-runtime\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js'
$patch = Join-Path $root 'harness\out\headless.patch.yml'
foreach ($required in $node, $bin, $patch) {
    if (-not (Test-Path $required)) { throw "Missing $required - run .\install.ps1 first." }
}
New-Item -ItemType Directory -Force $Workspace | Out-Null

# Headless cannot answer approval prompts; the sandbox mode bounds what tools may touch.
$env:DSH_PERMISSION_MODE = $Permission
# Claude must use the subscription login, never an API key or third-party endpoint.
Remove-Item Env:ANTHROPIC_API_KEY, Env:ANTHROPIC_BASE_URL, Env:ANTHROPIC_AUTH_TOKEN, Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue

$dshArgs = @($bin, '--profile', 'headless', '--patch', $patch)
if ($Json) { $dshArgs += '--json' }
$dshArgs += $Task

Push-Location $Workspace
try { & $node @dshArgs; $code = $LASTEXITCODE } finally { Pop-Location }
exit $code
