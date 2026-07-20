[CmdletBinding()]
param(
    [string] $Name = "SmartSketcherGUI",
    [string] $Python = "3.11"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

Set-Location -LiteralPath $PSScriptRoot

$pyInstallerVersion = "6.17.0"
$buildRoot = Join-Path -Path $PSScriptRoot -ChildPath ".exe-build"
$venvDir = Join-Path -Path $buildRoot -ChildPath ".venv"
$venvPython = Join-Path -Path $venvDir -ChildPath "Scripts\python.exe"
$entryPoint = Join-Path -Path $buildRoot -ChildPath "smart_sketcher_gui_entry.py"
$workPath = Join-Path -Path $buildRoot -ChildPath "pyinstaller-work"
$specPath = Join-Path -Path $buildRoot -ChildPath "pyinstaller-spec"
$distPath = Join-Path -Path $PSScriptRoot -ChildPath "dist"
$exePath = Join-Path -Path $distPath -ChildPath "$Name.exe"
$templateSource = Join-Path -Path $PSScriptRoot -ChildPath "app\templates"
$templateTarget = "app\templates"

function Invoke-External {
    param(
        [Parameter(Mandatory = $true)]
        [string] $FilePath,
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]] $Arguments
    )

    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$FilePath failed with exit code $LASTEXITCODE"
    }
}

function Invoke-DetectedPython {
    param(
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]] $Arguments
    )

    $allArguments = @($script:PythonLauncherArgs) + @($Arguments)
    Invoke-External -FilePath $script:PythonLauncher @allArguments
}

Write-Host "Building a compact Windows executable for smART sketcher GUI..."
Write-Host "Runtime packages bundled: FastAPI/Uvicorn/Jinja2, Pillow, python-multipart, and Bleak WinRT."
Write-Host "Build-only package: PyInstaller $pyInstallerVersion."
Write-Host ""

New-Item -ItemType Directory -Path $buildRoot, $distPath -Force | Out-Null

if (Test-Path -LiteralPath $exePath) {
    Remove-Item -LiteralPath $exePath -Force
}
if (Test-Path -LiteralPath $venvDir) {
    Remove-Item -LiteralPath $venvDir -Recurse -Force
}

if (Get-Command uv -ErrorAction SilentlyContinue) {
    Invoke-External -FilePath "uv" "venv" "--python" $Python $venvDir
    Invoke-External -FilePath "uv" "pip" "install" "--python" $venvPython "--no-cache" "." "pyinstaller==$pyInstallerVersion"
}
else {
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $script:PythonLauncher = "python"
        $script:PythonLauncherArgs = @()
    }
    elseif (Get-Command py -ErrorAction SilentlyContinue) {
        $script:PythonLauncher = "py"
        $script:PythonLauncherArgs = @("-3")
    }
    else {
        throw "Python $Python or newer is required when uv is not installed."
    }

    Invoke-DetectedPython "-c" "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
    Invoke-DetectedPython "-m" "venv" $venvDir
    Invoke-External -FilePath $venvPython "-m" "ensurepip" "--upgrade"
    Invoke-External -FilePath $venvPython "-m" "pip" "install" "--upgrade" "pip" "setuptools"
    Invoke-External -FilePath $venvPython "-m" "pip" "install" "--no-cache-dir" "." "pyinstaller==$pyInstallerVersion"
}

@'
from multiprocessing import freeze_support

from app.main import main


if __name__ == "__main__":
    freeze_support()
    main()
'@ | Set-Content -LiteralPath $entryPoint -Encoding UTF8

$pyInstallerArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onefile",
    "--console",
    "--log-level", "WARN",
    "--name", $Name,
    "--distpath", $distPath,
    "--workpath", $workPath,
    "--specpath", $specPath,
    "--paths", $PSScriptRoot,
    "--add-data", "$templateSource;$templateTarget",
    "--hidden-import", "uvicorn.loops.asyncio",
    "--hidden-import", "uvicorn.protocols.http.auto",
    "--hidden-import", "uvicorn.protocols.http.h11_impl",
    "--hidden-import", "uvicorn.lifespan.on",
    "--hidden-import", "bleak.backends.winrt.client",
    "--hidden-import", "bleak.backends.winrt.scanner",
    "--hidden-import", "bleak.backends.winrt.util",
    "--hidden-import", "winrt.runtime",
    "--hidden-import", "winrt.windows.devices.bluetooth",
    "--hidden-import", "winrt.windows.devices.bluetooth.advertisement",
    "--hidden-import", "winrt.windows.devices.bluetooth.genericattributeprofile",
    "--hidden-import", "winrt.windows.devices.enumeration",
    "--hidden-import", "winrt.windows.devices.radios",
    "--hidden-import", "winrt.windows.foundation",
    "--hidden-import", "winrt.windows.foundation.collections",
    "--hidden-import", "winrt.windows.storage.streams",
    "--exclude-module", "bleak.backends.bluezdbus",
    "--exclude-module", "bleak.backends.corebluetooth",
    "--exclude-module", "bleak.backends.p4android",
    "--exclude-module", "dbus_fast",
    "--exclude-module", "objc",
    "--exclude-module", "tkinter",
    "--exclude-module", "unittest",
    "--exclude-module", "doctest",
    "--exclude-module", "pydoc",
    "--exclude-module", "pytest",
    "--exclude-module", "IPython",
    "--exclude-module", "jupyter",
    "--exclude-module", "matplotlib",
    "--exclude-module", "numpy",
    "--exclude-module", "pandas",
    "--exclude-module", "pip",
    "--exclude-module", "setuptools",
    "--exclude-module", "wheel"
)

$stripCommand = Get-Command strip -ErrorAction SilentlyContinue
if ($stripCommand) {
    $pyInstallerArgs += "--strip"
}

$upxCommand = Get-Command upx -ErrorAction SilentlyContinue
if ($upxCommand) {
    $pyInstallerArgs += @("--upx-dir", (Split-Path -Path $upxCommand.Source -Parent))
}
else {
    $pyInstallerArgs += "--noupx"
}

$pyInstallerArgs += $entryPoint

Invoke-External -FilePath $venvPython @pyInstallerArgs

if (-not (Test-Path -LiteralPath $exePath)) {
    throw "Expected executable was not created: $exePath"
}

$exe = Get-Item -LiteralPath $exePath
$sizeMb = $exe.Length / 1MB
Write-Host ""
Write-Host ("Built {0} ({1:N1} MB)." -f $exe.FullName, $sizeMb)
Write-Host "Run it with:"
Write-Host "  .\dist\$Name.exe"
