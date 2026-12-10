$ErrorActionPreference = 'Stop'
$apiDir = $PSScriptRoot
$projectDir = (Resolve-Path (Join-Path $apiDir '../../..')).Path
$dashDir = Join-Path $projectDir 'DASH'
$credentialScript = Join-Path $projectDir 'Use-MariaDB-Test.ps1'
$apiPort = 8011
$dashPort = 4300
$demoConfig = Join-Path $apiDir '.env.demo'
$pidFile = Join-Path $apiDir '.demo-pids.json'
$cli = Join-Path $dashDir 'node_modules/@angular/cli/bin/ng.js'

if (-not (Test-Path -LiteralPath $demoConfig)) { throw 'Execute bootstrap_demo.py primeiro para criar os dados de teste.' }
if (-not (Test-Path -LiteralPath $cli)) { throw 'Angular CLI não foi encontrado no DASH do CORUJA.' }
if (Get-NetTCPConnection -State Listen -LocalPort $apiPort,$dashPort -ErrorAction SilentlyContinue) {
  throw "Uma das portas de teste ($apiPort ou $dashPort) está ocupada."
}

. $credentialScript
$env:DB_NAME = 'coruja_bi_test'
$env:PLANEJAMENTO_API = "http://127.0.0.1:$apiPort"
python (Join-Path $apiDir 'apply_demo_migrations.py')
if ($LASTEXITCODE -ne 0) { throw 'Falha ao preparar o schema de demonstração.' }

$previousSecret = $env:SECRET_KEY
try {
  if (-not $env:SECRET_KEY) { $env:SECRET_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))" }
  $apiProcess = Start-Process -FilePath (Get-Command python).Source -ArgumentList @('run_demo.py','--port',"$apiPort") -WorkingDirectory $apiDir -WindowStyle Hidden -RedirectStandardOutput (Join-Path $apiDir 'demo-api.log') -RedirectStandardError (Join-Path $apiDir 'demo-api-error.log') -PassThru
} finally {
  if ($null -eq $previousSecret) { Remove-Item Env:SECRET_KEY -ErrorAction SilentlyContinue }
  else { $env:SECRET_KEY = $previousSecret }
}

$previousProxy = $env:CORUJA_DASH_API_TARGET
try {
  $env:CORUJA_DASH_API_TARGET = $env:PLANEJAMENTO_API
  $dashProcess = Start-Process -FilePath (Get-Command node).Source -ArgumentList @('node_modules/@angular/cli/bin/ng.js','serve','--host','127.0.0.1','--port',"$dashPort") -WorkingDirectory $dashDir -WindowStyle Hidden -RedirectStandardOutput (Join-Path $apiDir 'demo-dash.log') -RedirectStandardError (Join-Path $apiDir 'demo-dash-error.log') -PassThru
} finally {
  if ($null -eq $previousProxy) { Remove-Item Env:CORUJA_DASH_API_TARGET -ErrorAction SilentlyContinue }
  else { $env:CORUJA_DASH_API_TARGET = $previousProxy }
}

@{ apiPid = $apiProcess.Id; dashPid = $dashProcess.Id } | ConvertTo-Json | Set-Content -LiteralPath $pidFile
for ($attempt = 0; $attempt -lt 45; $attempt++) {
  try {
    $health = Invoke-RestMethod "$env:PLANEJAMENTO_API/planejamento/health" -TimeoutSec 2
    $page = Invoke-WebRequest "http://127.0.0.1:$dashPort/" -TimeoutSec 2 -UseBasicParsing
    if ($health.service -eq 'planejamento' -and $page.StatusCode -eq 200) { break }
  } catch { Start-Sleep -Seconds 1 }
}
if ($attempt -ge 45) { throw "Não foi possível iniciar os serviços. Consulte $apiDir\demo-api.log e $apiDir\demo-dash.log" }
python (Join-Path $apiDir 'ensure_coruja_demo_login.py')
if ($LASTEXITCODE -ne 0) { throw 'Falha ao preparar as contas de teste para o login do CORUJA.' }
python (Join-Path $apiDir 'populate_it_plan_2027.py') --only-if-missing
if ($LASTEXITCODE -ne 0) { throw 'Falha ao carregar o planejamento de TI 2027.' }
Write-Host "CORUJA de teste em http://127.0.0.1:$dashPort/planejamento"
