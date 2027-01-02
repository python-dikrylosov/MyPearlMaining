param(
    [string]$Version = "1.0.3",
    [string]$MinerExe = "",
    [string]$Python = "",
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Find-Python {
    param([string]$Preferred)
    if ($Preferred -and (Test-Path $Preferred)) { return $Preferred }
    $known = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    if (Test-Path $known) { return $known }
    $known2 = Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"
    if (Test-Path $known2) { return $known2 }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and ($cmd.Source -notmatch "WindowsApps")) { return $cmd.Source }
    throw "Python 3.12+ not found. Install it or pass -Python <path-to-python.exe>"
}

$py = Find-Python -Preferred $Python
Write-Host ("Python: " + $py)
& $py --version

# --- OneZeroMiner 1.8.7 -----------------------------------------------------
$minerUrl = "https://github.com/OneZeroMiner/onezerominer/releases/download/v1.8.7/onezerominer-win64-1.8.7.zip"
$minerSha256 = "F3FEA2C2A369376D573E8559B50B3A5B6CA23AFCD2561115392BD7804C7C5720"

if (-not $MinerExe) {
    $local = Join-Path $root "onezerominer\onezerominer.exe"
    if (Test-Path $local) { $MinerExe = $local }
}
if (-not $MinerExe) {
    $sibling = Join-Path $root "..\onezerominer-win64-1.8.7\onezerominer-win64-1.8.7\onezerominer.exe"
    if (Test-Path $sibling) { $MinerExe = (Resolve-Path $sibling).Path }
}
if (-not $MinerExe) {
    $cache = Join-Path $root "build\cache"
    New-Item -ItemType Directory -Force -Path $cache | Out-Null
    $zip = Join-Path $cache "onezerominer-win64-1.8.7.zip"
    if (-not (Test-Path $zip)) {
        Write-Host ("Downloading OneZeroMiner 1.8.7: " + $minerUrl)
        Invoke-WebRequest -Uri $minerUrl -OutFile $zip -UseBasicParsing
    }
    $hash = (Get-FileHash $zip -Algorithm SHA256).Hash
    if ($hash -ne $minerSha256) {
        throw ("OneZeroMiner zip SHA256 mismatch: " + $hash)
    }
    $extract = Join-Path $cache "onezerominer"
    if (Test-Path $extract) { Remove-Item $extract -Recurse -Force }
    Expand-Archive -Path $zip -DestinationPath $extract -Force
    $found = Get-ChildItem $extract -Recurse -Filter "onezerominer.exe" | Select-Object -First 1
    if (-not $found) { throw "onezerominer.exe not found in archive" }
    $MinerExe = $found.FullName
}
if (-not (Test-Path $MinerExe)) { throw ("Miner exe not found: " + $MinerExe) }
Write-Host ("Miner: " + $MinerExe)

# --- build dependencies -----------------------------------------------------
& $py -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing build requirements..."
    & $py -m pip install -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
}
& $py -c "import PIL" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $py -m pip install -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
}

# --- stage files ------------------------------------------------------------
$build = Join-Path $root "build"
$stage = Join-Path $build "stage"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null
Copy-Item $MinerExe (Join-Path $stage "onezerominer.exe") -Force

$fv = $Version
if ($fv -notmatch "^\d+\.\d+\.\d+\.\d+$") {
    if ($fv -match "^\d+\.\d+\.\d+$") { $fv = $fv + ".0" } else { $fv = "1.0.0.0" }
}
$vi = (Get-Content (Join-Path $root "version_info.txt") -Raw).Replace("1.0.0.0", $fv)
$viPath = Join-Path $build "version_info.txt"
Set-Content -Path $viPath -Value $vi -Encoding ASCII

# --- PyInstaller onefile ----------------------------------------------------
$dist = Join-Path $root "dist"
New-Item -ItemType Directory -Force -Path $dist | Out-Null
$pyiArgs = @(
    "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
    "--name", "PearlMinerGUI",
    "--icon", (Join-Path $root "assets\logo.ico"),
    "--add-binary", ("{0};." -f (Join-Path $stage "onezerominer.exe")),
    "--add-data", ("{0};assets" -f (Join-Path $root "assets")),
    "--version-file", $viPath,
    "--distpath", $dist,
    "--workpath", (Join-Path $build "pyi"),
    "--specpath", $build,
    (Join-Path $root "pearl_miner.py")
)
& $py @pyiArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$builtExe = Join-Path $dist "PearlMinerGUI.exe"
if (-not (Test-Path $builtExe)) { throw "Built exe not found" }

# --- Inno Setup installer ---------------------------------------------------
if (-not $SkipInstaller) {
    $iscc = ""
    $cands = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    )
    foreach ($c in $cands) { if (Test-Path $c) { $iscc = $c; break } }
    if (-not $iscc) {
        $cmd = Get-Command iscc -ErrorAction SilentlyContinue
        if ($cmd) { $iscc = $cmd.Source }
    }
    if ($iscc) {
        Write-Host ("Inno Setup: " + $iscc)
        & $iscc ("/DMyAppVersion=" + $Version) (Join-Path $root "installer.iss")
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
    } else {
        Write-Warning "ISCC.exe not found - installer skipped (install Inno Setup 6)"
    }
}

Write-Host ""
Write-Host "Build finished:"
Get-ChildItem $dist -Filter "*.exe" | ForEach-Object {
    Write-Host ("  " + $_.FullName + "  (" + [math]::Round($_.Length / 1MB, 1) + " MB)")
}
