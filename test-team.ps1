<#
.SYNOPSIS
  End-to-end test: orchestrator delegates code to agent_coder, then asks Claude to review.
  Pass = exit 0, workspace\e2e\fizzbuzz.py exists and runs, transcript mentions Claude's review.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$ws = Join-Path $root 'workspace\e2e'
if (Test-Path $ws) { Remove-Item -Recurse -Force $ws }
New-Item -ItemType Directory -Force $ws | Out-Null

$task = @"
End-to-end team test. Steps:
1. Use agent_coder to create fizzbuzz.py in $ws : a function fizzbuzz(n) returning the list for 1..n, plus a __main__ block printing fizzbuzz(15) one per line.
2. Run it yourself with python and check the output.
3. Call mcp__claude__ask_claude (mode read, cwd $ws) asking Claude to review fizzbuzz.py in at most 5 lines.
4. Report which team member/model did each step and Claude's verdict.
"@

$log = Join-Path $root 'workspace\e2e-run.jsonl'
& (Join-Path $root 'run-team.ps1') -Workspace $ws -Json $task | Tee-Object -FilePath $log | Out-Null
$code = $LASTEXITCODE
$final = Get-Content $log | ForEach-Object { try { $_ | ConvertFrom-Json } catch {} } | Where-Object type -eq 'final' | Select-Object -Last 1
$tools = (Get-Content $log | Select-String '"type":"tool_call"' | ForEach-Object { ($_.Line | ConvertFrom-Json).tool }) -join ', '

Write-Host "exit code : $code"
Write-Host "tools used: $tools"
Write-Host "file      : $(Test-Path (Join-Path $ws 'fizzbuzz.py'))"
Write-Host "---- final answer ----"
Write-Host ($final | ConvertTo-Json -Depth 6)
if ($code) { Write-Host "stderr lines above show the failing route (MISSING_CREDENTIAL = add that key in Harness Settings -> Models)." }
exit $code
