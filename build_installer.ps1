param(
    [switch]$SignFiles,
    # Use the packs already in installer-output\packs (built from the same release).
    [switch]$ReusePacks
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$CompilerCandidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$Compiler = $CompilerCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
$Python = Join-Path $Root "work\gmfss-venv\Scripts\python.exe"

if (-not $Compiler) {
    throw "Inno Setup 6 is not installed. Install it, then run build_installer.ps1 again."
}
if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction Stop).Source
    Write-Host "Using current Python runtime: $Python"
}

& $Python (Join-Path $Root "release_audit.py") (Join-Path $Root "release\Oniflow")
if ($LASTEXITCODE -ne 0) { throw "Release security audit failed. Rebuild the portable package first." }

if (-not $ReusePacks) {
    # The extra PyTorch builds (GTX 10-series, AMD), made by build_extra_torch.py.
    $ExtraTorch = foreach ($Build in "legacy", "amd") {
        $Folder = Join-Path $Root "$Build-torch\site-packages"
        if (-not (Test-Path $Folder)) { throw "Run build_extra_torch.py $Build first: $Folder is missing." }
        $Folder
    }
    & $Python (Join-Path $Root "build_download_packs.py") (Join-Path $Root "release\Oniflow") @ExtraTorch
    if ($LASTEXITCODE -ne 0) { throw "Building the download packs failed." }
}

& $Compiler (Join-Path $Root "installer.iss")
if ($LASTEXITCODE -ne 0) { throw "Installer compilation failed." }

$Installer = Get-ChildItem (Join-Path $Root "installer-output") -Filter "Oniflow-Setup-*.exe" |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
if (-not $Installer) { throw "Compiled installer was not found." }

if ($SignFiles) {
    & (Join-Path $Root "sign_oniflow.ps1") -Paths @($Installer.FullName)
}

$Uploads = @($Installer) + @(Get-ChildItem (Join-Path $Root "installer-output\packs") -Filter "*.zip")
$ChecksumLines = $Uploads | ForEach-Object { "$((Get-FileHash $_.FullName -Algorithm SHA256).Hash)  $($_.Name)" }
Set-Content -Path (Join-Path $Root "installer-output\SHA256SUMS.txt") -Value $ChecksumLines -Encoding ascii

Write-Host "Installer created in installer-output. Upload it together with every zip in installer-output\packs:"
Write-Host "Setup downloads them from the release of the same version."
