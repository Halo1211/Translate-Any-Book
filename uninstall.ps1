# Translate Any Book (TAB) - Windows uninstaller
# Removes the private Python environment and the tab command.
# NEVER deletes workspace\, settings.yaml or any book.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
if ([string]::IsNullOrEmpty($ProjectRoot)) { $ProjectRoot = (Get-Location).Path }
Set-Location -Path $ProjectRoot

Write-Host ''
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host '  Translate Any Book (TAB) - Uninstaller for Windows' -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ''
Write-Host 'This removes the private Python environment and the tab command.'
Write-Host 'Your books, settings and workspace are NEVER deleted.'
Write-Host ''

$Removed = @()

$VenvDir = Join-Path $ProjectRoot '.venv'
if (Test-Path -LiteralPath $VenvDir) {
    Write-Host 'Removing .venv ...'
    try {
        Remove-Item -LiteralPath $VenvDir -Recurse -Force
        $Removed += '.venv'
    } catch {
        Write-Host ''
        Write-Host 'ERROR: .venv could not be removed (a file may be in use).' -ForegroundColor Red
        Write-Host 'Close any TAB windows and run this uninstaller again.'
        exit 1
    }
} else {
    Write-Host '.venv was not found - nothing to remove.'
}

$TabCmd = Join-Path $ProjectRoot 'tab.cmd'
if (Test-Path -LiteralPath $TabCmd) {
    Write-Host 'Removing tab.cmd ...'
    try {
        Remove-Item -LiteralPath $TabCmd -Force
        $Removed += 'tab.cmd'
    } catch {
        Write-Host ''
        Write-Host 'ERROR: tab.cmd could not be removed. Close any TAB windows and try again.' -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host 'tab.cmd was not found - nothing to remove.'
}
$OpenCmd = Join-Path $ProjectRoot 'Open-TAB.cmd'
if (Test-Path -LiteralPath $OpenCmd) {
    Remove-Item -LiteralPath $OpenCmd -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path -LiteralPath $OpenCmd)) { $Removed += 'Open-TAB.cmd' }
}

# Old broken environments that the installer renamed aside.
$BrokenDirs = @(Get-ChildItem -LiteralPath $ProjectRoot -Directory -Filter '.venv.broken-*' -ErrorAction SilentlyContinue)
foreach ($BrokenDir in $BrokenDirs) {
    Write-Host ('Removing old broken environment ' + $BrokenDir.Name + ' ...')
    try {
        Remove-Item -LiteralPath $BrokenDir.FullName -Recurse -Force
        $Removed += $BrokenDir.Name
    } catch {
        Write-Host ('WARNING: could not remove ' + $BrokenDir.Name + ' - you can delete it by hand.') -ForegroundColor Yellow
    }
}

Write-Host ''
if ($Removed.Count -eq 0) {
    Write-Host 'Nothing needed to be removed.'
} else {
    Write-Host ('Removed: ' + ($Removed -join ', '))
}

Write-Host ''
Write-Host 'Kept (never touched by this uninstaller):' -ForegroundColor Green
if (Test-Path -LiteralPath (Join-Path $ProjectRoot 'workspace')) {
    Write-Host '  - workspace\'
}
if (Test-Path -LiteralPath (Join-Path $ProjectRoot 'settings.yaml')) {
    Write-Host '  - settings.yaml'
}
Write-Host '  - all books and translated output'
Write-Host ''
Write-Host 'Uninstall finished.' -ForegroundColor Green
exit 0
