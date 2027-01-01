$venvPython = '.venv\Scripts\python.exe'
$stamp = '.venv\requirements.installed.txt'
$hadVenv = [bool]$env:VIRTUAL_ENV
$activated = $false
$exitCode = 1

function Find-BasePython {
    $check = 'import sys; sys.exit(sys.version_info < (3, 10))'
    foreach ($candidate in @('py', '-3'), @('python')) {
        if (-not (Get-Command $candidate[0] -ErrorAction SilentlyContinue)) { continue }
        $prefix = @($candidate | Select-Object -Skip 1)
        & $candidate[0] @prefix -c $check 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) { return $candidate }
    }
    throw 'Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".'
}

Push-Location $PSScriptRoot
try {
    # 1. Create the virtual environment if it is missing
    if (-not (Test-Path $venvPython)) {
        $base = @(Find-BasePython)
        $prefix = @($base | Select-Object -Skip 1)
        Write-Host 'Creating virtual environment in .venv ...'
        & $base[0] @prefix -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment.' }
    }

    # 2. Activate it
    . .\.venv\Scripts\Activate.ps1
    $activated = $true

    # 3. Install packages only if requirements.txt changed since the last successful install
    $upToDate = (Test-Path $stamp) -and
        ((Get-FileHash requirements.txt).Hash -eq (Get-FileHash $stamp).Hash)
    if (-not $upToDate) {
        Write-Host 'Installing packages ...'
        python -m pip install --disable-pip-version-check -r requirements.txt
        if ($LASTEXITCODE -ne 0) {
            throw 'Package installation failed. If this keeps happening, delete the .venv folder and run this script again.'
        }
        Copy-Item requirements.txt $stamp -Force
    }

    # 4. Launch the app
    Write-Host 'Launching ac2evo Studio ...'
    python -m ac2evo studio @args
    if ($LASTEXITCODE -ne 0) { throw 'ac2evo Studio exited with an error. See the messages above.' }
    $exitCode = 0
}
catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
}
finally {
    # Leave the caller's terminal as it was, unless a virtual environment was already active
    if ($activated -and -not $hadVenv -and (Get-Command deactivate -ErrorAction SilentlyContinue)) { deactivate }
    Pop-Location
}
exit $exitCode
