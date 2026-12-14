# Translate Any Book (TAB) - Windows installer
# Compatible with Windows PowerShell 5.1 and newer.
# Nothing is installed system-wide. PATH and ExecutionPolicy are never changed.
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$NoWizard,
    [switch]$Repair
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
if ([string]::IsNullOrEmpty($ProjectRoot)) { $ProjectRoot = (Get-Location).Path }
Set-Location -Path $ProjectRoot

$VenvDir    = Join-Path $ProjectRoot '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$VenvConfig = Join-Path $VenvDir 'pyvenv.cfg'

function Write-Header {
    Write-Host ''
    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host '  Translate Any Book (TAB) - Installer for Windows' -ForegroundColor Cyan
    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host ''
    Write-Host 'This sets up TAB in a private folder next to this script.'
    Write-Host 'Nothing is installed system-wide, and your PATH is not changed.'
    Write-Host ''
}

function Write-Step {
    param([string]$Message)
    Write-Host ''
    Write-Host ('==> ' + $Message) -ForegroundColor Cyan
}

function Write-Would {
    param([string]$Message)
    Write-Host ('[dry-run] Would ' + $Message) -ForegroundColor Yellow
}

function Write-Fail {
    param([string]$Message)
    Write-Host ''
    Write-Host ('ERROR: ' + $Message) -ForegroundColor Red
}

function Find-Python {
    # Tries "py -3" first, then "python". Returns $null if no Python >= 3.10.
    $candidates = @(
        @{ Exe = 'py'; Args = @('-3') },
        @{ Exe = 'python'; Args = @() }
    )
    foreach ($candidate in $candidates) {
        $exe = $candidate.Exe
        $argList = $candidate.Args
        if ($null -eq (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        $versionText = $null
        $exitCode = 1
        try {
            $oldEap = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            $versionText = & $exe @argList -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null
            $exitCode = $LASTEXITCODE
            $ErrorActionPreference = $oldEap
        } catch {
            $ErrorActionPreference = 'Stop'
            continue
        }
        if ($exitCode -ne 0 -or $null -eq $versionText) { continue }
        if ($versionText -is [array]) { $versionText = $versionText[$versionText.Count - 1] }
        $versionText = ([string]$versionText).Trim()
        $parsed = $null
        try { $parsed = [version]$versionText } catch { continue }
        if ($null -ne $parsed -and $parsed -ge [version]'3.10') {
            return @{ Exe = $exe; Args = $argList; Version = $versionText }
        }
    }
    return $null
}

function Get-UniqueBrokenPath {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $candidate = Join-Path $ProjectRoot ('.venv.broken-' + $stamp)
    $counter = 1
    while (Test-Path -LiteralPath $candidate) {
        $candidate = Join-Path $ProjectRoot ('.venv.broken-' + $stamp + '-' + $counter)
        $counter = $counter + 1
    }
    return $candidate
}

Write-Header

if ($DryRun) {
    Write-Host 'DRY RUN: nothing will be created, changed or installed.' -ForegroundColor Yellow
}
if ($Repair) {
    Write-Host 'Repair mode: the TAB package and its dependencies will be reinstalled.' -ForegroundColor Yellow
}

# ---------------------------------------------------------------- Python -----
Write-Step 'Looking for Python 3.10 or newer'
$python = Find-Python
if ($null -eq $python) {
    Write-Fail 'Python 3.10 or newer was not found on this computer.'
    Write-Host ''
    Write-Host 'Please install Python first:'
    Write-Host '  1. Open https://www.python.org/downloads/'
    Write-Host '  2. Download and run the Python installer.'
    Write-Host '  3. Tick "Add Python to PATH" on the first screen.'
    Write-Host ''
    Write-Host 'Then double-click install.bat again.'
    exit 1
}
$PythonExe = $python.Exe
$PythonArgs = $python.Args
$PythonLabel = $PythonExe
if ($PythonArgs.Count -gt 0) { $PythonLabel = $PythonExe + ' ' + ($PythonArgs -join ' ') }
Write-Host ('Found Python ' + $python.Version + ' (using: ' + $PythonLabel + ')')

# ------------------------------------------------------------------ venv -----
Write-Step 'Checking the private Python environment (.venv)'
$venvExists = Test-Path -LiteralPath $VenvDir
$venvHealthy = $false
if ($venvExists) {
    $venvHealthy = (Test-Path -LiteralPath $VenvConfig) -and (Test-Path -LiteralPath $VenvPython)
}
if ($venvExists -and -not $venvHealthy) {
    $brokenPath = Get-UniqueBrokenPath
    $brokenName = Split-Path -Path $brokenPath -Leaf
    if ($DryRun) {
        Write-Would ('rename the incomplete .venv to ' + $brokenName)
    } else {
        Write-Host ('Existing .venv is incomplete - renaming it to ' + $brokenName)
        Rename-Item -LiteralPath $VenvDir -NewName $brokenName
    }
    $venvExists = $false
}
if ($venvExists) {
    Write-Host 'Existing .venv found - reusing it.'
} else {
    if ($DryRun) {
        Write-Would 'create a new .venv with the detected Python'
    } else {
        Write-Host 'Creating .venv ...'
        & $PythonExe @PythonArgs -m venv $VenvDir
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPython)) {
            Write-Fail 'The virtual environment could not be created.'
            Write-Host 'Try closing other TAB windows, deleting .venv and running install.bat again.'
            exit 1
        }
    }
}

# ------------------------------------------------------------------- pip -----
Write-Step 'Updating pip'
if ($DryRun) {
    Write-Would 'run: .venv\Scripts\python.exe -m pip install --upgrade pip'
} else {
    & $VenvPython -m pip install --upgrade pip --quiet
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'pip could not be updated. Check your internet connection and try again.'
        exit 1
    }
}

Write-Step 'Installing Translate Any Book'
if ($DryRun) {
    if ($Repair) {
        Write-Would 'run: .venv\Scripts\python.exe -m pip install -e . --upgrade --force-reinstall'
    } else {
        Write-Would 'run: .venv\Scripts\python.exe -m pip install -e .'
    }
} else {
    if ($Repair) {
        & $VenvPython -m pip install -e . --quiet --upgrade --force-reinstall
    } else {
        & $VenvPython -m pip install -e . --quiet
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'The installation failed. The error message from pip is shown above.'
        Write-Host 'Check your internet connection, then run install.bat again.'
        exit 1
    }
}

# --------------------------------------------------------------- tab.cmd -----
Write-Step 'Creating the tab command (tab.cmd)'
$TabCmdPath = Join-Path $ProjectRoot 'tab.cmd'
$TabCmdLines = @(
    '@echo off',
    '"%~dp0.venv\Scripts\python.exe" -m translate_any_book.cli %*'
)
if ($DryRun) {
    Write-Would 'write tab.cmd in the project folder'
} else {
    Set-Content -LiteralPath $TabCmdPath -Value ($TabCmdLines -join [Environment]::NewLine) -Encoding ASCII
    Write-Host 'Created tab.cmd'
}
# A file to double-click: opens a window in this folder where `tab <command>` works as written in the guides.
$OpenCmdPath = Join-Path $ProjectRoot 'Open-TAB.cmd'
$OpenCmdLines = @(
    '@echo off',
    'cd /d "%~dp0"',
    'set "PATH=%~dp0;%PATH%"',
    'title Translate Any Book',
    'echo.',
    'echo   Translate Any Book is ready. Type a command and press Enter, for example:',
    'echo.',
    'echo     tab doctor      check this computer and your AI tools',
    'echo     tab setup       choose AI tools and the language',
    'echo     tab --help      list every command',
    'echo.',
    'cmd /k prompt TAB$G$S'
)
if ($DryRun) {
    Write-Would 'write "Open-TAB.cmd" (double-click it to open a TAB window)'
} else {
    Set-Content -LiteralPath $OpenCmdPath -Value ($OpenCmdLines -join [Environment]::NewLine) -Encoding ASCII
    Write-Host 'Created "Open-TAB.cmd"'
}

# ---------------------------------------------------------------- doctor -----
Write-Step 'Checking the installation (tab doctor)'
if ($DryRun) {
    Write-Would 'run: tab doctor'
} else {
    & $VenvPython -m translate_any_book.cli doctor
    if ($LASTEXITCODE -ne 0) {
        Write-Host ''
        Write-Host 'The doctor reported problems (see above).' -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- wizard -----
Write-Host 'For scanned books, see docs/INSTALL.md#optional-local-ocr-and-layout-tools.'
Write-Host 'OCR engines and model downloads are optional setup steps.'
Write-Step 'Setup wizard'
if ($NoWizard) {
    Write-Host 'Skipped (-NoWizard). You can run it later from this folder with: tab setup --easy'
} elseif (Test-Path -LiteralPath 'settings.yaml' -PathType Leaf) {
    Write-Host 'Existing settings kept. To change them, run: tab setup'
} elseif ($DryRun) {
    Write-Would 'ask "Run the setup wizard now? [Y/n]" and run: tab setup --easy'
} else {
    $answer = Read-Host 'Run the setup wizard now? [Y/n]'
    $runWizard = $null -ne $answer
    if ($null -ne $answer) {
        $trimmed = $answer.Trim()
        if ($trimmed -ne '' -and $trimmed -notmatch '^[Yy]') { $runWizard = $false }
    }
    if ($runWizard) {
        & $VenvPython -m translate_any_book.cli setup --easy
        if ($LASTEXITCODE -ne 0) {
            Write-Host ''
            Write-Host 'The setup wizard exited with an error. You can run it again with: tab setup --easy' -ForegroundColor Yellow
        }
    } else {
        Write-Host 'Skipped. You can run it later from this folder with: tab setup --easy'
    }
}

Write-Host ''
if ($DryRun) {
    Write-Host 'Dry run finished - no changes were made.' -ForegroundColor Green
} else {
    Write-Host 'Done.' -ForegroundColor Green
    Write-Host 'To use TAB: double-click "Open-TAB.cmd" in this folder, then type for example: tab doctor'
    Write-Host 'In PowerShell, type .\tab instead of tab (for example: .\tab doctor).'
    Write-Host 'After setup: tab auto "My Book.pdf" runs the whole workflow.'
}
exit 0
