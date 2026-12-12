<#
.SYNOPSIS
  Keep node_modules OUT of the (Google-Drive-synced) project tree.
  Creates %DISCOM_DEV_HOME%\nm\<key> and a directory junction <Dir>\node_modules -> that folder.
.USAGE
  powershell -File scripts\link-node-modules.ps1 main\frontend
  powershell -File scripts\link-node-modules.ps1 simulator\frontend
  Then run `npm install` normally inside that directory.
#>
param([Parameter(Mandatory = $true)][string]$Dir)

$ErrorActionPreference = 'Stop'
$dev = if ($env:DISCOM_DEV_HOME) { $env:DISCOM_DEV_HOME } else { Join-Path $env:LOCALAPPDATA 'discom-dev' }
$full = (Resolve-Path -LiteralPath $Dir).Path
$leaf = Split-Path $full -Leaf
$parent = Split-Path (Split-Path $full -Parent) -Leaf
$key = "${parent}_${leaf}"
$target = Join-Path $dev "nm\$key"
New-Item -ItemType Directory -Force -Path $target | Out-Null

$link = Join-Path $full 'node_modules'
if (Test-Path -LiteralPath $link) {
    $item = Get-Item -LiteralPath $link -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Write-Host "node_modules already linked -> $($item.Target)"
        exit 0
    }
    if ((Get-ChildItem -LiteralPath $link -Force | Measure-Object).Count -gt 0) {
        throw "$link exists as a real, non-empty directory. Delete it first (it would be synced by Drive)."
    }
    Remove-Item -LiteralPath $link -Force
}
New-Item -ItemType Junction -Path $link -Target $target | Out-Null
Write-Host "linked $link -> $target"
