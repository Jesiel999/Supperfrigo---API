$ErrorActionPreference = 'Stop'
$apiDir = $PSScriptRoot
$projectDir = (Resolve-Path (Join-Path $apiDir '../../..')).Path
$dashDir = Join-Path $projectDir 'PLANEJAMENTO/DASH'
$credentialScript = Join-Path $projectDir 'Use-MariaDB-Test.ps1'
$apiPort = 8011
$dashPort = 4300
$demoConfig = Join-Path $apiDir '.env.demo'
$pidFile = Join-Path $apiDir '.demo-pids.json'

if (-not (Test-Path -LiteralPath $demoConfig)) { throw 'Execute scripts/bootstrap_demo.py primeiro para criar os dados da demonstração.' }
. $credentialScript
$env:DB_NAME = 'coruja_bi_test'
$env:DEMO_MODE = '1'
$env:CORS_ORIGINS = "http://localhost:$dashPort,http://127.0.0.1:$dashPort"
$env:PLANEJAMENTO_API = "http://127.0.0.1:$apiPort"
Get-Content -LiteralPath $demoConfig | ForEach-Object {
  if ($_ -match '^DEMO_PASSWORD=(.*)$') { $env:DEMO_PASSWORD = $matches[1] }
  if ($_ -match '^DEMO_TENANT_ID=(.*)$') { $env:DEMO_TENANT_ID = $matches[1] }
}
python (Join-Path $apiDir 'apply_demo_migrations.py')
if ($LASTEXITCODE -ne 0) { throw 'Falha ao preparar o schema de demonstração.' }

$existingDash = Get-NetTCPConnection -State Listen -LocalPort $dashPort -ErrorAction SilentlyContinue
if ($existingDash) { throw "A porta $dashPort já está ocupada; escolha outra porta livre antes de iniciar a demonstração." }
$existingApi = Get-NetTCPConnection -State Listen -LocalPort $apiPort -ErrorAction SilentlyContinue
if ($existingApi) {
  try {
    $health = Invoke-RestMethod "http://127.0.0.1:$apiPort/health" -TimeoutSec 2
    if ($health.service -ne 'planejamento') { throw "A porta $apiPort já está ocupada por outro serviço." }
    $apiProcess = Get-Process -Id $existingApi[0].OwningProcess
  } catch { throw "A porta $apiPort já está ocupada; encerre o outro serviço antes de iniciar esta demonstração." }
} else {
  $apiProcess = Start-Process -FilePath (Get-Command python).Source -ArgumentList @('run_demo.py','--port',"$apiPort") -WorkingDirectory $apiDir -WindowStyle Hidden -RedirectStandardOutput (Join-Path $apiDir 'demo-api.log') -RedirectStandardError (Join-Path $apiDir 'demo-api-error.log') -PassThru
}

$moduleTarget = Join-Path $projectDir 'DASH/node_modules'
$moduleLink = Join-Path $dashDir 'node_modules'
if (-not (Test-Path -LiteralPath $moduleLink)) {
  if (-not (Test-Path -LiteralPath $moduleTarget)) { throw 'Dependências Angular da CORUJA não foram encontradas.' }
  New-Item -ItemType Junction -Path $moduleLink -Target $moduleTarget | Out-Null
}
$cli = Join-Path $moduleLink '@angular\cli\bin\ng.js'
if (-not (Test-Path -LiteralPath $cli)) { throw 'Angular CLI não foi encontrado no conjunto de dependências local.' }
$dashProcess = Start-Process -FilePath (Get-Command node).Source -ArgumentList @($cli,'serve','--host','127.0.0.1','--port',"$dashPort") -WorkingDirectory $dashDir -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dashDir 'demo-dash.log') -RedirectStandardError (Join-Path $dashDir 'demo-dash-error.log') -PassThru

@{ apiPid = $apiProcess.Id; dashPid = $dashProcess.Id; nodeModulesTarget = $moduleTarget } | ConvertTo-Json | Set-Content -LiteralPath $pidFile
for ($attempt = 0; $attempt -lt 45; $attempt++) {
  try {
    $health = Invoke-RestMethod "http://127.0.0.1:$apiPort/health" -TimeoutSec 2
    $page = Invoke-WebRequest "http://127.0.0.1:$dashPort/" -TimeoutSec 2 -UseBasicParsing
    if ($health.service -eq 'planejamento' -and $page.StatusCode -eq 200) { break }
  } catch { Start-Sleep -Seconds 1 }
}
if ($attempt -ge 45) { throw "Não foi possível iniciar os serviços. Consulte $apiDir\demo-api.log e $dashDir\demo-dash.log" }
Write-Host "Demonstração disponível em http://localhost:$dashPort"
Write-Host "API de teste: http://127.0.0.1:$apiPort/health | Banco: coruja_bi_test"
python (Join-Path $apiDir 'populate_it_plan_2027.py') --only-if-missing
if ($LASTEXITCODE -ne 0) { throw 'Falha ao carregar o planejamento de TI 2027.' }
