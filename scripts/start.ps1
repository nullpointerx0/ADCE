# Start the whole ADCE demonstration with Docker on Windows. Run scripts\start.bat, which calls this. Safe to run again:
# it keeps .env and every volume. Needs only Docker with Compose v2. Linux and macOS: scripts/start.sh (the same steps).
#
# ADCE_NO_BROWSER=1 does not open the page; ADCE_START_TIMEOUT=seconds changes the wait (default 600).
# Keep this file ASCII and compatible with Windows PowerShell 5.1.

# 'Continue' on purpose: docker writes progress to stderr, and every command's exit code is checked here.
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$envFile = Join-Path $root '.env'

$timeout = 600
if ($env:ADCE_START_TIMEOUT) { $timeout = [int]$env:ADCE_START_TIMEOUT }

function Stop-WithMessage([string]$Message) {
    Write-Host ""
    Write-Host $Message -ForegroundColor Red
    exit 1
}

# The value compose would use: the environment first, then .env, then the default given.
function Get-Setting([string]$Name, [string]$Default = '') {
    $value = [Environment]::GetEnvironmentVariable($Name)
    if ($null -eq $value -and (Test-Path -LiteralPath $envFile)) {
        foreach ($line in Get-Content -LiteralPath $envFile) {
            if ($line -match "^\s*$Name\s*=(.*)$") {
                $value = ($Matches[1] -replace '\s#.*$', '').Trim()
                if ($value -match '^"(.*)"$' -or $value -match "^'(.*)'$") { $value = $Matches[1] }
            }
        }
    }
    if ($value) { return $value }
    return $Default
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Stop-WithMessage "Docker is not installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/), start it, then run this again."
}
$version = docker compose version --short 2>$null
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage "Docker Compose v2 is not available ('docker compose' does not work). Install or update Docker Desktop, then run this again."
}
if (-not ("$version" -match '^v?(\d+)\.' -and [int]$Matches[1] -ge 2)) {
    Stop-WithMessage "Docker Compose v2 or later is needed; this is '$version'. Update Docker Desktop."
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage "The Docker engine is not answering. Start Docker Desktop, wait until it says it is running, then run this again."
}

if (-not (Test-Path -LiteralPath $envFile)) {
    $project = ''
    foreach ($line in (docker compose -f docker-compose.yml config)) {
        if ($line -match '^name: (.+)$') { $project = $Matches[1]; break }
    }
    if (-not $project) { Stop-WithMessage "docker compose could not read docker-compose.yml (see the message above)." }
    $pattern = '^' + [regex]::Escape($project) + '_(pgdata|mongodata|anchordata|cm_keys|anchor_keys|pgadmindata)$'
    $existing = @(docker volume ls -q | Where-Object { $_ -match $pattern })
    if ($existing.Count -gt 0) {
        Stop-WithMessage @"
There is no .env here, but volumes of the project '$project' already exist:
  $($existing -join ' ')
A new .env would have new passwords and keys that do not match the data in them, so nothing was changed.
Either put the .env that belongs to these volumes back in this folder, or, only if you do not need their data,
remove them yourself (this deletes the data): docker volume rm $($existing -join ' ')
To keep them and run a second, separate copy, clone into a folder with a different name.
"@
    }
    Write-Host "No .env yet: creating one with fresh random passwords (the first run downloads and builds images)."
    docker compose -f docker/setup.yml run --rm --build make-env
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $envFile)) {
        Stop-WithMessage "Creating .env failed (see the messages above). The first start needs an internet connection."
    }
}

# An existing .env is read, never changed.
$services = @(docker compose --profile tools config --services)
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage "docker compose cannot use this .env (see the message above). Nothing was changed."
}
if ($services -notcontains 'init') {
    Stop-WithMessage @"
This .env does not load docker/compose.demo.yml through COMPOSE_FILE, so it is not a container demonstration .env
(a copy of .env.example, used for development with make, looks like this). It was not changed.
If you do not need it, or its volumes, move it away and run this again. If it belongs to a development setup you want
to keep, use a second clone in a folder with a different name for the demonstration. See docs/guides/CONTAINERS.md.
"@
}
$email = Get-Setting 'PGADMIN_DEFAULT_EMAIL'
if (-not $email -or -not (Get-Setting 'PGADMIN_DEFAULT_PASSWORD')) {
    Stop-WithMessage "This .env has no pgAdmin login. Add PGADMIN_DEFAULT_EMAIL and your own PGADMIN_DEFAULT_PASSWORD to it, then run this again."
}

# Ports. A port this project's own running container already publishes is not a conflict.
function Test-PortBusy([int]$Port) {
    # A listener on any of these keeps 127.0.0.1:port from working as expected, and binding alone does not show a
    # 0.0.0.0 listener on Windows. The bind attempt catches ports Windows has reserved.
    foreach ($listener in [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()) {
        if ($listener.Port -eq $Port -and @('127.0.0.1', '0.0.0.0', '::') -contains $listener.Address.ToString()) { return $true }
    }
    try {
        $socket = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Port)
        $socket.ExclusiveAddressUse = $true
        $socket.Start()
        $socket.Stop()
        return $false
    } catch {
        return $true
    }
}

$ports = @(
    @{ Service = 'demo-ui'; Inside = 8765; Name = ''; Default = 8765; Label = 'demonstration page' }
    @{ Service = 'postgres'; Inside = 5432; Name = 'ADCE_POSTGRES_PORT'; Default = 5432; Label = 'PostgreSQL' }
    @{ Service = 'mongo'; Inside = 27017; Name = 'ADCE_MONGO_PORT'; Default = 27017; Label = 'MongoDB evidence store' }
    @{ Service = 'mongo-anchor'; Inside = 27017; Name = 'ADCE_ANCHOR_PORT'; Default = 27018; Label = 'MongoDB anchor store' }
    @{ Service = 'api'; Inside = 8000; Name = 'ADCE_API_PORT'; Default = 8000; Label = 'API' }
    @{ Service = 'pgadmin'; Inside = 80; Name = 'ADCE_PGADMIN_PORT'; Default = 5050; Label = 'pgAdmin' }
)
$busy = @()
$seen = @()
foreach ($entry in $ports) {
    $text = "$($entry.Default)"
    if ($entry.Name) { $text = Get-Setting $entry.Name $text }
    if ($text -notmatch '^\d{1,5}$' -or [int]$text -lt 1 -or [int]$text -gt 65535) {
        Stop-WithMessage "$($entry.Name) in .env is '$text', not a port number."
    }
    $port = [int]$text
    if ($seen -contains $port) {
        Stop-WithMessage "Port $port is set for two services. Give each ADCE_*_PORT in .env its own number (8765 is taken by the demonstration page)."
    }
    $seen += $port
    $ours = docker compose --profile tools port $entry.Service $entry.Inside 2>$null
    if ("$ours" -eq "127.0.0.1:$port") { continue }
    if (Test-PortBusy $port) {
        if ($entry.Name) {
            $busy += "  Port $port ($($entry.Label)) is already in use. Stop the program using it, or set $($entry.Name)=<free port> in .env."
        } else {
            $busy += "  Port $port ($($entry.Label)) is already in use. This port is fixed: stop the program or stack using it."
        }
    }
}
if ($busy.Count -gt 0) { Stop-WithMessage ("Cannot start:`n" + ($busy -join "`n") + "`nThen run this again.") }

function Stop-WithDiagnosis([string]$Message) {
    Write-Host ""
    Write-Host $Message -ForegroundColor Red
    Write-Host ""
    docker compose --profile tools ps -a
    Write-Host "`nLast lines of the init log:"
    docker compose --profile tools logs --tail 40 init
    Write-Host "`nOther logs: docker compose logs <service>. Your data and .env were kept."
    exit 1
}

Write-Host "Starting the services (the first start takes several minutes)..."
docker compose --profile tools up -d --build
if ($LASTEXITCODE -ne 0) {
    # Building looks up the base images online. Without a connection, images that are already here can still be started.
    $images = @(docker compose --profile tools config --images | Sort-Object -Unique)
    if ($images.Count -eq 0) { Stop-WithDiagnosis "docker compose up failed." }
    $missing = @($images | Where-Object { docker image inspect $_ *> $null; $LASTEXITCODE -ne 0 })
    if ($missing.Count -gt 0) {
        Stop-WithMessage @"
docker compose up failed (see the messages above), and these images are not on this machine yet:
  $($missing -join "`n  ")
The first start needs an internet connection to download and build them. Connect, then run this again. Your data and .env were kept.
"@
    }
    Write-Host ""
    Write-Host "WARNING: building or starting failed (see the messages above). Every image is already on this machine, so trying" -ForegroundColor Yellow
    Write-Host "again without building. The images may be out of date: after a git pull, start once with an internet connection." -ForegroundColor Yellow
    Write-Host ""
    docker compose --profile tools up -d --no-build
    if ($LASTEXITCODE -ne 0) { Stop-WithDiagnosis "docker compose up failed, also without building." }
}

$demoUrl = 'http://127.0.0.1:8765/'
$pgadminUrl = "http://127.0.0.1:$(Get-Setting 'ADCE_PGADMIN_PORT' '5050')/"
$urls = @("http://127.0.0.1:$(Get-Setting 'ADCE_API_PORT' '8000')/v1/health", $demoUrl, "${pgadminUrl}misc/ping")

function Test-Answers([string]$Url) {
    try {
        $null = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri $Url -ErrorAction Stop
        return $true
    } catch {
        return $false
    }
}

Write-Host "Waiting until the initialisation has finished and the pages answer..."
$clock = [System.Diagnostics.Stopwatch]::StartNew()
while ($true) {
    $state = ''
    $container = docker compose ps -a -q init
    if ($container) { $state = "$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' $container)" }
    if ($state -eq 'exited 0') {
        if (@($urls | Where-Object { -not (Test-Answers $_) }).Count -eq 0) { break }
    } elseif ($state -like 'exited *') {
        Stop-WithDiagnosis "The initialisation failed ($state)."
    }
    if ($clock.Elapsed.TotalSeconds -ge $timeout) { Stop-WithDiagnosis "Not ready after $timeout seconds (init: $state)." }
    Start-Sleep -Seconds 3
}

Write-Host ""
Write-Host "ADCE is running." -ForegroundColor Green
Write-Host "  Demonstration page : $demoUrl"
Write-Host "  pgAdmin            : $pgadminUrl"
Write-Host "  pgAdmin email      : $email"
Write-Host "  pgAdmin password   : PGADMIN_DEFAULT_PASSWORD in $envFile"
Write-Host "Stop with scripts\stop.bat (keeps the data). Run scripts\start.bat to start again."

if (-not $env:ADCE_NO_BROWSER) { Start-Process $demoUrl }
exit 0
