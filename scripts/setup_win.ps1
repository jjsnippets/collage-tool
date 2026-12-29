# setup_win.ps1 - one-command Windows 11 setup for Collage Tool.
#
# Usage (from the repository root):
#     powershell -ExecutionPolicy Bypass -File scripts\setup_win.ps1
#
# The script:
#   1. Installs dependencies with `uv sync --extra dev` when uv is available,
#      otherwise creates .venv with Python 3.11/3.12 and runs pip install -e .[dev].
#   2. Uses ffmpeg.exe/ffprobe.exe from bin\ when present, otherwise system
#      PATH, and downloads a static Windows FFmpeg build into bin\ only if
#      the tools are missing from both locations.
#   3. Verifies both FFmpeg tools and prints the run/test commands.

# --- Configuration ----------------------------------------------------------
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$VenvDir = ".venv"
$BinDir = "bin"
$DevExtra = ".[dev]"
$PythonVersions = @("3.12", "3.11")
$FfmpegZipUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
$FfmpegTools = @("ffmpeg", "ffprobe")
$ExeSuffix = ".exe"

# --- Helpers ----------------------------------------------------------------
function Write-Step {
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Find-SystemPython {
    # Prefer the Windows py launcher with a supported version, then plain python.
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($version in $PythonVersions) {
            & py "-$version" -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @("py", "-$version")
            }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        & python -c "import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] < (3, 13) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            return @("python")
        }
    }
    return $null
}

function Invoke-PythonCommand {
    param(
        [Parameter(Mandatory = $true)][string[]]$Command,
        [string[]]$Arguments = @()
    )
    $exe = $Command[0]
    $allArgs = @()
    if ($Command.Count -gt 1) {
        $allArgs += $Command[1..($Command.Count - 1)]
    }
    $allArgs += $Arguments
    & $exe @allArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed: $exe $($allArgs -join ' ')"
    }
}

# --- Main -------------------------------------------------------------------
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Step "Setting up Collage Tool in $RepoRoot"

$venvPython = Join-Path $VenvDir "Scripts\python.exe"
$hasUv = $null -ne (Get-Command uv -ErrorAction SilentlyContinue)

if ($hasUv) {
    Write-Step "Installing dependencies with uv (uv sync --extra dev)"
    & uv sync --extra dev
    if ($LASTEXITCODE -ne 0) {
        throw "uv sync failed."
    }
} else {
    $pythonCommand = Find-SystemPython
    if ($null -eq $pythonCommand) {
        throw "Python 3.11 or 3.12 was not found. Install it from https://www.python.org/downloads/ and re-run this script."
    }

    if (-not (Test-Path $venvPython)) {
        Write-Step "Creating virtual environment in $VenvDir"
        Invoke-PythonCommand -Command $pythonCommand -Arguments @("-m", "venv", $VenvDir)
    } else {
        Write-Step "Using existing virtual environment in $VenvDir"
    }

    Write-Step "Installing dependencies (pip install -e $DevExtra)"
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) {
        throw "pip upgrade failed."
    }
    & $venvPython -m pip install -e $DevExtra
    if ($LASTEXITCODE -ne 0) {
        throw "pip install failed."
    }
}

if (-not (Test-Path $venvPython)) {
    throw "Virtual environment was not created at $VenvDir. Check the Python/uv output above."
}

Write-Step "Checking FFmpeg (bundled $BinDir\ffmpeg.exe + ffprobe.exe, or system PATH)"

function Resolve-FfmpegTool {
    param([Parameter(Mandatory = $true)][string]$Tool)
    $bundled = Join-Path $BinDir "$Tool$ExeSuffix"
    if (Test-Path $bundled) {
        return (Resolve-Path $bundled).Path
    }
    $onPath = Get-Command $Tool -ErrorAction SilentlyContinue
    if ($null -ne $onPath -and -not [string]::IsNullOrWhiteSpace($onPath.Source)) {
        return $onPath.Source
    }
    return $null
}

$ffmpegPath = Resolve-FfmpegTool -Tool "ffmpeg"
$ffprobePath = Resolve-FfmpegTool -Tool "ffprobe"

if ($null -eq $ffmpegPath -or $null -eq $ffprobePath) {
    Write-Host "FFmpeg is not available in $BinDir or on PATH; downloading a static Windows FFmpeg build into $BinDir ..."
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    } catch {
        # Newer runtimes already enforce a secure default.
    }
    $tmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("collage-ffmpeg-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
    $zipPath = Join-Path $tmpDir "ffmpeg.zip"
    $extractDir = Join-Path $tmpDir "extract"
    try {
        Invoke-WebRequest -Uri $FfmpegZipUrl -OutFile $zipPath -UseBasicParsing
        Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
        foreach ($tool in $FfmpegTools) {
            $found = Get-ChildItem -Path $extractDir -Recurse -Filter "$tool$ExeSuffix" |
                Select-Object -First 1
            if ($null -eq $found) {
                throw "Could not find $tool$ExeSuffix in the downloaded archive."
            }
            Copy-Item -Path $found.FullName -Destination (Join-Path $BinDir "$tool$ExeSuffix") -Force
        }
    } catch {
        Write-Warning "FFmpeg download failed: $($_.Exception.Message)"
    } finally {
        Remove-Item -Path $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    # Re-resolve: prefer the newly bundled binaries, then any remaining PATH tool.
    $ffmpegPath = Resolve-FfmpegTool -Tool "ffmpeg"
    $ffprobePath = Resolve-FfmpegTool -Tool "ffprobe"
} else {
    Write-Host "  Found existing FFmpeg; skipping download."
}

if ($null -eq $ffmpegPath -or $null -eq $ffprobePath) {
    throw "FFmpeg/FFprobe not found. Place ffmpeg.exe and ffprobe.exe in '$BinDir\' or install FFmpeg and add it to PATH."
}

$ffmpegOutput = @(& $ffmpegPath -version 2>$null)
$ffmpegExit = $LASTEXITCODE
$ffmpegLine = ""
if ($ffmpegOutput.Count -gt 0) {
    $ffmpegLine = [string]$ffmpegOutput[0]
}
if ($ffmpegExit -ne 0 -or [string]::IsNullOrWhiteSpace($ffmpegLine)) {
    throw "ffmpeg at $ffmpegPath failed to run."
}

$ffprobeOutput = @(& $ffprobePath -version 2>$null)
$ffprobeExit = $LASTEXITCODE
$ffprobeLine = ""
if ($ffprobeOutput.Count -gt 0) {
    $ffprobeLine = [string]$ffprobeOutput[0]
}
if ($ffprobeExit -ne 0 -or [string]::IsNullOrWhiteSpace($ffprobeLine)) {
    throw "ffprobe at $ffprobePath failed to run."
}

Write-Host "  ffmpeg:  $ffmpegPath"
Write-Host "           $ffmpegLine"
Write-Host "  ffprobe: $ffprobePath"
Write-Host "           $ffprobeLine"

Write-Step "Setup complete"
Write-Host "Run the app:   .\$VenvDir\Scripts\collage-tool.exe"
Write-Host "               .\$VenvDir\Scripts\python.exe -m collage_tool"
Write-Host "Run tests:     .\$VenvDir\Scripts\python.exe -m pytest"
