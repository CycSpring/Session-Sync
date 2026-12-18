param(
    [string]$SessionFile,
    [string]$Destination,
    [ValidateSet('global', 'work', 'home')]
    [string]$Scope = 'global',
    [int]$MaxOutputChars = 2000,
    [int]$MaxToolCalls = 80,
    [int]$MaxMessages = 160
)

$ErrorActionPreference = 'Stop'

function Get-LatestSessionFile {
    $sessionsRoot = Join-Path $env:USERPROFILE '.codex\sessions'
    if (-not (Test-Path -LiteralPath $sessionsRoot)) {
        throw "Codex sessions folder not found: $sessionsRoot"
    }

    if ($env:CODEX_THREAD_ID) {
        $id = [guid]::Parse($env:CODEX_THREAD_ID).ToString()
        $current = @(Get-ChildItem -LiteralPath $sessionsRoot -Recurse -File -Filter "*-$id.jsonl")
        if ($current.Count -ne 1) { throw "Cannot identify thread $id. Specify -SessionFile." }
        return $current[0].FullName
    }
    Write-Warning 'No thread ID; selecting the newest session.'
    $latest = Get-ChildItem -LiteralPath $sessionsRoot -Recurse -File -Filter '*.jsonl' |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1

    if (-not $latest) {
        throw "No Codex session JSONL files found under: $sessionsRoot"
    }

    return $latest.FullName
}

function Get-DefaultDestination {
    $userValue = [Environment]::GetEnvironmentVariable('SESSION_SYNC_MEMORY_DIR', 'User')
    if (-not [string]::IsNullOrWhiteSpace($userValue)) {
        return $userValue
    }

    if (-not [string]::IsNullOrWhiteSpace($env:SESSION_SYNC_MEMORY_DIR)) {
        return $env:SESSION_SYNC_MEMORY_DIR
    }

    $machineValue = [Environment]::GetEnvironmentVariable('SESSION_SYNC_MEMORY_DIR', 'Machine')
    if (-not [string]::IsNullOrWhiteSpace($machineValue)) {
        return $machineValue
    }

    $configureScript = Join-Path $PSScriptRoot 'configure_memory_dir.ps1'
    throw @"
Session Sync memory directory is not configured.

Choose the memory folder before syncing. Either pass -Destination explicitly, set SESSION_SYNC_MEMORY_DIR, or run:

powershell -NoProfile -ExecutionPolicy Bypass -File "$configureScript"
"@
}

function Resolve-ScopedDestination {
    param(
        [string]$Root,
        [string]$MemoryScope
    )
    if ($MemoryScope -eq 'global') {
        return $Root
    }
    return (Join-Path $Root $MemoryScope)
}

if ([string]::IsNullOrWhiteSpace($SessionFile)) {
    $SessionFile = Get-LatestSessionFile
}

$SessionFile = (Resolve-Path -LiteralPath $SessionFile).Path

if ([string]::IsNullOrWhiteSpace($Destination)) {
    $Destination = Get-DefaultDestination
}
if ($Destination.Contains('鏂囨。') -or $Destination.Contains([char]0xfffd)) {
    throw 'Invalid memory path encoding. Check SESSION_SYNC_MEMORY_DIR or the explicit path.'
}

$DestinationRoot = $Destination
$Destination = Resolve-ScopedDestination -Root $DestinationRoot -MemoryScope $Scope

if (-not (Test-Path -LiteralPath $Destination)) {
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
}

$resolvedRoot = (Resolve-Path -LiteralPath $Destination).ProviderPath
$result = & python -B -X utf8 (Join-Path $PSScriptRoot 'session_export.py') $SessionFile $resolvedRoot $Scope $MaxMessages $MaxToolCalls $MaxOutputChars
if ($LASTEXITCODE -ne 0) { throw 'Session export failed; check source and destination.' }
Join-Path $resolvedRoot $result
