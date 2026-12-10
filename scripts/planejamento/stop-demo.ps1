$ErrorActionPreference = 'Stop'
$apiDir = $PSScriptRoot
$projectDir = (Resolve-Path (Join-Path $apiDir '../../..')).Path
$dashDir = Join-Path $projectDir 'PLANEJAMENTO/DASH'
$pidFile = Join-Path $apiDir '.demo-pids.json'
if (-not (Test-Path -LiteralPath $pidFile)) { Write-Host 'Nenhum processo de demonstração registrado.'; exit 0 }
$state = Get-Content -Raw -LiteralPath $pidFile | ConvertFrom-Json
foreach ($pidValue in @([int]$state.apiPid, [int]$state.dashPid)) {
  $process = Get-CimInstance Win32_Process -Filter "ProcessId = $pidValue" -ErrorAction SilentlyContinue
  if ($process -and ($process.CommandLine -match 'run_demo.py|ng.js')) { Stop-Process -Id $pidValue -Force -ErrorAction SilentlyContinue }
}
$moduleLink = Join-Path $dashDir 'node_modules'
if ($state.nodeModulesTarget -and (Test-Path -LiteralPath $moduleLink)) {
  $entry = Get-Item -Force -LiteralPath $moduleLink
  if ($entry.LinkType -eq 'Junction' -and (Resolve-Path -LiteralPath $entry.Target).Path -eq (Resolve-Path -LiteralPath $state.nodeModulesTarget).Path) {
    Remove-Item -LiteralPath $moduleLink
  }
}
Remove-Item -LiteralPath $pidFile -Force
Write-Host 'Serviços locais encerrados.'
