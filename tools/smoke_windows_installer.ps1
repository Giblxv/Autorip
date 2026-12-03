param(
    [string]$SetupPath = "Output\AutoRIP_Setup.exe",
    [Parameter(Mandatory = $true)][string]$ExpectedVersion,
    [int]$StartupTimeoutSeconds = 90,
    [switch]$ExercisePortFallback
)

$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT" -or $env:GITHUB_ACTIONS -ne "true") {
    throw "Execute este teste de instalação somente em um runner Windows descartável do GitHub Actions."
}
$repository = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$setup = (Resolve-Path (Join-Path $repository $SetupPath)).Path
$smokeRoot = Join-Path $env:RUNNER_TEMP ("AutoRIP-Install-Smoke-" + [guid]::NewGuid().ToString("N"))
$installation = Join-Path $smokeRoot "programa com espacos"
$dataHome = Join-Path $smokeRoot "dados"
$agentConfig = Join-Path $env:APPDATA "AutoRIP\print-agent.json"
$autoripConfig = Join-Path $env:APPDATA "AutoRIP\autorip.json"
New-Item -ItemType Directory -Force -Path $dataHome | Out-Null
$settings = @{
    offline_mode = $true; auto_mode = $false; auto_update = $false; label_enabled = $false
    hot_folder = (Join-Path $dataHome "entrada")
    output_folder = (Join-Path $dataHome "saida")
    done_folder = (Join-Path $dataHome "concluidos")
    error_folder = (Join-Path $dataHome "erros")
    printed_folder = (Join-Path $dataHome "impressos")
}
[System.IO.File]::WriteAllText((Join-Path $dataHome "autorip.json"),
    ($settings | ConvertTo-Json -Compress), [System.Text.UTF8Encoding]::new($false))
$previous = @{}
foreach ($name in @('AUTORIP_HOME', 'AUTORIP_NOBROWSER', 'AUTORIP_BIND_HOST', 'AUTORIP_ALLOWED_HOSTS')) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$app = $null
$listener = $null
try {
    foreach ($configPath in @($agentConfig, $autoripConfig)) {
        if (Test-Path -LiteralPath $configPath) { Remove-Item -LiteralPath $configPath -Force }
    }
    $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS',
        '/TASKS=""', ('/DIR="{0}"' -f $installation), ('/LOG="{0}"' -f (Join-Path $smokeRoot 'install.log')))
    $installed = Start-Process -FilePath $setup -ArgumentList $arguments -Wait -PassThru
    if ($installed.ExitCode -ne 0) { throw "Inno Setup retornou $($installed.ExitCode)." }
    $exe = Join-Path $installation "AutoRIP.exe"
    $agentExe = Join-Path $installation "PrintExpAgent.exe"
    if (-not (Test-Path -LiteralPath $agentExe)) { throw 'PrintExpAgent.exe não foi instalado.' }
    if (-not (Test-Path -LiteralPath $agentConfig)) { throw 'print-agent.json não foi criado pelo instalador.' }
    $agentSettings = Get-Content -LiteralPath $agentConfig -Raw | ConvertFrom-Json
    if ($agentSettings.uipi_guard -ne $true) { throw 'O instalador não ativou uipi_guard por padrão.' }
    $compiled = Join-Path $repository "dist\AutoRIP\AutoRIP.exe"
    if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ne
        (Get-FileHash -LiteralPath $compiled -Algorithm SHA256).Hash) {
        throw "O executável instalado difere do compilado."
    }
    $env:AUTORIP_HOME = $dataHome
    $env:AUTORIP_NOBROWSER = '1'
    $env:AUTORIP_BIND_HOST = '127.0.0.1'
    $env:AUTORIP_ALLOWED_HOSTS = '127.0.0.1,localhost'
    if ($ExercisePortFallback) {
        try {
            $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 8765)
            $listener.ExclusiveAddressUse = $true
            $listener.Start()
        } catch {
            if ($null -ne $listener) { $listener.Stop(); $listener = $null }
            Write-Host 'Porta 8765 já ocupada; o aplicativo deverá usar outra porta.'
        }
    }
    $console = Join-Path $smokeRoot 'console.log'
    $app = Start-Process -FilePath $exe -ArgumentList '--web' -WorkingDirectory $installation -PassThru `
        -RedirectStandardOutput $console -RedirectStandardError (Join-Path $smokeRoot 'stderr.log')
    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    $state = $null
    $baseUrl = $null
    while ($timer.Elapsed.TotalSeconds -lt $StartupTimeoutSeconds) {
        $app.Refresh()
        if ($app.HasExited) { throw "O aplicativo instalado encerrou antes de iniciar: $($app.ExitCode)." }
        $logs = @($console, (Join-Path $dataHome 'autorip.log')) | ForEach-Object {
            if (Test-Path -LiteralPath $_) { Get-Content -LiteralPath $_ -Raw -ErrorAction SilentlyContinue }
        }
        if (($logs -join "`n") -match 'AutoRIP em (http://127\.0\.0\.1:\d+)/') {
            $baseUrl = $Matches[1]
            try {
                $state = Invoke-RestMethod -Uri "$baseUrl/api/state" -TimeoutSec 3
                break
            } catch { }
        }
        Start-Sleep -Milliseconds 500
    }
    if ($null -eq $state) { throw "O aplicativo instalado não iniciou em $StartupTimeoutSeconds segundos." }
    if ($state.locked -ne $true -or $state.version -ne $ExpectedVersion) {
        throw "Versão incorreta ou estado anônimo inseguro no aplicativo instalado."
    }
    if ($ExercisePortFallback -and ([uri]$baseUrl).Port -eq 8765) {
        throw 'A prova de fallback não utilizou outra porta.'
    }
    if (@(Get-ChildItem -LiteralPath $settings.output_folder -Filter '*.PRT' -File).Count -ne 0) {
        throw 'O teste sem trabalhos gerou um PRT inesperado.'
    }
    $password = @{new = ('Smoke-' + [guid]::NewGuid().ToString('N'))} | ConvertTo-Json -Compress
    $login = Invoke-RestMethod -Uri "$baseUrl/api/setpass" -Method Post -ContentType 'application/json' -Body $password
    Invoke-RestMethod -Uri "$baseUrl/api/shutdown" -Method Post -ContentType 'application/json' `
        -Headers @{'X-Token' = $login.token} -Body '{}' | Out-Null
    if (-not $app.WaitForExit(30000) -or $app.ExitCode -ne 0) { throw 'O aplicativo instalado não encerrou corretamente.' }
    # Reinstalação: atualizar mantém a configuração; remover e instalar do zero
    # desinstala a versão anterior; /WIPECONFIG apaga só a configuração.
    $appData = Join-Path $env:APPDATA 'AutoRIP'
    $keepArt = Join-Path $appData 'impressos\arte-do-cliente.png'
    New-Item -ItemType Directory -Force -Path (Split-Path $keepArt) | Out-Null
    [System.IO.File]::WriteAllBytes($keepArt, [byte[]](1, 2, 3))
    $marker = 'smoke-' + [guid]::NewGuid().ToString('N')
    foreach ($step in @(
            @{name = 'atualizar'; extra = @(); keepsConfig = $true},
            @{name = 'remover e instalar'; extra = @('/CLEANINSTALL=1'); keepsConfig = $true},
            @{name = 'remover, apagar configuração e instalar'; extra = @('/CLEANINSTALL=1', '/WIPECONFIG=1'); keepsConfig = $false})) {
        $agentSettings = Get-Content -LiteralPath $agentConfig -Raw | ConvertFrom-Json
        $agentSettings | Add-Member -NotePropertyName smoke_marker -NotePropertyValue $marker -Force
        [System.IO.File]::WriteAllText($agentConfig, ($agentSettings | ConvertTo-Json -Compress), [System.Text.UTF8Encoding]::new($false))
        $log = Join-Path $smokeRoot ('reinstall-' + [guid]::NewGuid().ToString('N') + '.log')
        $again = Start-Process -FilePath $setup -Wait -PassThru -ArgumentList (@('/VERYSILENT', '/SUPPRESSMSGBOXES',
            '/NORESTART', '/SP-', '/NOICONS', '/TASKS=""', ('/DIR="{0}"' -f $installation), ('/LOG="{0}"' -f $log)) + $step.extra)
        if ($again.ExitCode -ne 0) { throw "Reinstalação ($($step.name)) retornou $($again.ExitCode)." }
        if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ne
            (Get-FileHash -LiteralPath $compiled -Algorithm SHA256).Hash) {
            throw "Reinstalação ($($step.name)): executável incorreto."
        }
        if (-not (Test-Path -LiteralPath $agentConfig)) { throw "Reinstalação ($($step.name)): print-agent.json ausente." }
        $kept = (Get-Content -LiteralPath $agentConfig -Raw | ConvertFrom-Json).smoke_marker -eq $marker
        if ($kept -ne $step.keepsConfig) { throw "Reinstalação ($($step.name)): configuração mantida = $kept." }
        $uninstallLog = Get-Content -LiteralPath $log -Raw
        if (($step.extra.Count -gt 0) -ne ($uninstallLog -match 'AutoRIP-clean-install: uninstalling')) {
            Write-Host $uninstallLog
            throw "Reinstalação ($($step.name)): desinstalação anterior inesperada ou ausente."
        }
        if (-not (Test-Path -LiteralPath $keepArt)) { throw "Reinstalação ($($step.name)) apagou artes do usuário." }
        Write-Host "Reinstalação aprovada: $($step.name)."
    }
    Write-Host "SMOKE APROVADO: instalação íntegra, PrintExpAgent instalado, uipi_guard ativo, versão $ExpectedVersion, API protegida, porta real e encerramento."
} finally {
    if ($null -ne $listener) { $listener.Stop() }
    if ($null -ne $app) {
        try {
            $app.Refresh()
            if (-not $app.HasExited) { & taskkill.exe /PID $app.Id /T /F | Out-Null; $app.WaitForExit(10000) | Out-Null }
        } catch { Write-Warning "Limpeza do processo: $($_.Exception.Message)" }
    }
    foreach ($name in $previous.Keys) { [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process') }
    $uninstaller = Join-Path $installation 'unins000.exe'
    if (Test-Path -LiteralPath $uninstaller) {
        try {
            $removed = Start-Process -FilePath $uninstaller -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' -Wait -PassThru
            if ($removed.ExitCode -ne 0) { Write-Warning "Desinstalador retornou $($removed.ExitCode)." }
        } catch { Write-Warning "Limpeza da instalação: $($_.Exception.Message)" }
    }
}
exit 0
