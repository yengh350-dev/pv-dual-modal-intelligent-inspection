param([switch]$BasicOnly)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed (exit $LASTEXITCODE): $Exe. See output above." }
}

try {
    $Python = $null
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $Candidate = & py -3.11 (Join-Path $PSScriptRoot 'check_python.py') --executable 2>$null
        if ($LASTEXITCODE -eq 0) { $Python = "$Candidate".Trim() }
    }
    $Default = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'
    if (-not $Python -and (Test-Path -LiteralPath $Default)) { $Python = $Default }
    if (-not $Python) {
        Write-Host 'Python 3.11 not found. Installing for the current user through winget...'
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw 'Install 64-bit Python 3.11 from python.org, then run this installer again.'
        }
        Invoke-Checked -Exe 'winget' -Arguments @('install','--exact','--id','Python.Python.3.11','--scope','user','--accept-source-agreements','--accept-package-agreements')
        if (Test-Path -LiteralPath $Default) { $Python = $Default }
        if (-not $Python) { throw 'Python installed. Close this window and run 01-install.cmd again.' }
    }
    Invoke-Checked -Exe $Python -Arguments @((Join-Path $PSScriptRoot 'check_python.py'))
    $Venv = Join-Path $Root '.venv-win'
    $Runtime = Join-Path $Venv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $Runtime)) {
        Invoke-Checked -Exe $Python -Arguments @('-m','venv',$Venv)
    }
    Invoke-Checked -Exe $Runtime -Arguments @((Join-Path $PSScriptRoot 'check_python.py'))
    Invoke-Checked -Exe $Runtime -Arguments @('-m','pip','install','--upgrade','pip')
    Invoke-Checked -Exe $Runtime -Arguments @('-m','pip','install','-r',(Join-Path $Root 'backend\requirements.txt'))
    if (-not $BasicOnly) {
        Write-Host 'Installing CPU inference. No NVIDIA GPU or CUDA is required.'
        Invoke-Checked -Exe $Runtime -Arguments @('-m','pip','install','torch==2.7.1','torchvision==0.22.1','--index-url','https://download.pytorch.org/whl/cpu')
        Invoke-Checked -Exe $Runtime -Arguments @('-m','pip','install','-r',(Join-Path $Root 'backend\requirements-ml.txt'))
        Invoke-Checked -Exe $Runtime -Arguments @('-m','pip','install','--no-deps','-r',(Join-Path $Root 'backend\requirements-registration.txt'))
    }
    Invoke-Checked -Exe $Runtime -Arguments @('-m','pip','check')
    if (-not $BasicOnly) {
        Invoke-Checked -Exe $Runtime -Arguments @((Join-Path $PSScriptRoot 'windows_launcher.py'),'--check')
    }
    Write-Host 'Installation complete. Double-click 02-start.cmd.'
    if ($BasicOnly) { Write-Host 'Basic-only mode: inference dependencies were NOT installed.' }
    exit 0
} catch {
    Write-Host ('INSTALLATION FAILED: ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host 'Do not use inference until installation succeeds. Retry 01-install.cmd after correcting the error.'
    exit 1
}
