#Requires -Version 5.1
<#
    automation の時刻トリガー（automation timer）から呼ばれるラッパー。アンブレラのルート（.umbrella-root）へ移ってから
    アップロードと取り込みを、同じロックのあいだに 1 回実行し、その終了コードを返す。
    タスクスケジューラの PATH には依存しない。検索は呼ばない。
#>
$ErrorActionPreference = "Stop"

function Find-UmbrellaRoot([string]$Start) {
    $dir = $Start
    while ($dir) {
        if (Test-Path -LiteralPath (Join-Path $dir ".umbrella-root")) {
            return $dir
        }
        $parent = Split-Path -Parent $dir
        if (-not $parent -or $parent -eq $dir) {
            return $null
        }
        $dir = $parent
    }
    return $null
}

function Find-Mise {
    $cmd = Get-Command mise -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    $candidates = @()
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "mise\mise.exe")
    }
    if ($env:USERPROFILE) {
        $candidates += (Join-Path $env:USERPROFILE ".local\bin\mise.exe")
    }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    return $null
}

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    $mise = Find-Mise
    if (-not $mise) {
        return $null
    }
    $found = & $mise which uv
    if ($LASTEXITCODE -ne 0 -or -not $found) {
        return $null
    }
    return "$found".Trim()
}

$root = Find-UmbrellaRoot $PSScriptRoot
if (-not $root) {
    Write-Error "umbrella root (.umbrella-root) was not found"
    exit 1
}
Set-Location -LiteralPath $root

$uv = Find-Uv
if (-not $uv) {
    Write-Error "uv was not found on PATH or via mise"
    exit 1
}
$uvDir = Split-Path -Parent $uv
if ($uvDir) {
    $env:PATH = "$uvDir;$env:PATH"
}

$requirements = Join-Path $root "infra\agent-log-archive\requirements.txt"
$script = Join-Path $root "infra\agent-log-archive\scripts\upload.py"
& $uv run --with-requirements $requirements python $script daily
exit $LASTEXITCODE
