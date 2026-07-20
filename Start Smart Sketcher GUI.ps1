[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "smART sketcher GUI"
Set-Location -LiteralPath $PSScriptRoot

function Pause-And-Exit {
    param(
        [Parameter(Mandatory = $true)]
        [int] $ExitCode
    )

    Write-Host ""
    [void] (Read-Host "Press Enter to exit")
    exit $ExitCode
}

function Exit-DependencyFailed {
    Write-Host ""
    Write-Host "Dependency setup failed. See the messages above for details."
    Pause-And-Exit -ExitCode 1
}

function Invoke-DetectedPython {
    param(
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]] $Arguments
    )

    $allArguments = @($script:PythonLauncherArgs) + @($Arguments)
    & $script:PythonLauncher @allArguments
}

Write-Host "Starting smART sketcher GUI..."
Write-Host "This window must stay open while the app is running."
Write-Host ""

if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv sync --frozen
    if ($LASTEXITCODE -ne 0) {
        Exit-DependencyFailed
    }

    & uv run smart-sketcher-gui
    $exitCode = $LASTEXITCODE

    Write-Host ""
    if ($exitCode -ne 0) {
        Write-Host "smART sketcher GUI stopped with exit code $exitCode."
    }
    else {
        Write-Host "smART sketcher GUI has stopped."
    }

    Pause-And-Exit -ExitCode $exitCode
}

Write-Host "uv was not found. Using a local Python virtual environment instead."
Write-Host ""

if (Get-Command python -ErrorAction SilentlyContinue) {
    $script:PythonLauncher = "python"
    $script:PythonLauncherArgs = @()
}
elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $script:PythonLauncher = "py"
    $script:PythonLauncherArgs = @("-3")
}
else {
    Write-Host "Python 3.11 or newer is required to start smART sketcher GUI."
    Write-Host "Install Python from https://www.python.org/downloads/windows/ and run this file again."
    Pause-And-Exit -ExitCode 1
}

Invoke-DetectedPython @("-c", "import sys; print(f'Using Python {sys.version.split()[0]}'); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)")
if ($LASTEXITCODE -ne 0) {
    Write-Host "Python 3.11 or newer is required to start smART sketcher GUI."
    Pause-And-Exit -ExitCode 1
}

$venvPython = Join-Path -Path $PSScriptRoot -ChildPath ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    Invoke-DetectedPython @("-m", "venv", ".venv")
    if ($LASTEXITCODE -ne 0) {
        Exit-DependencyFailed
    }
}

& $venvPython -m ensurepip --upgrade *> $null
& $venvPython -m pip install --upgrade pip setuptools
if ($LASTEXITCODE -ne 0) {
    Exit-DependencyFailed
}

& $venvPython -m pip install -e .
if ($LASTEXITCODE -ne 0) {
    Exit-DependencyFailed
}

& $venvPython -m app.main
$exitCode = $LASTEXITCODE

Write-Host ""
if ($exitCode -ne 0) {
    Write-Host "smART sketcher GUI stopped with exit code $exitCode."
}
else {
    Write-Host "smART sketcher GUI has stopped."
}

Pause-And-Exit -ExitCode $exitCode
