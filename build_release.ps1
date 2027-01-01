param(
    [switch]$NativeLauncher,
    [switch]$SignFiles,
    [switch]$SkipLauncherBuild,
    [switch]$SkipRuntimeCopy,
    [switch]$SkipRuntimePrune
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $Root "work\gmfss-venv\Scripts\python.exe"
$DependencySitePackages = Join-Path $Root "work\gmfss-venv\Lib\site-packages"
$IntegrityAdmin = Join-Path $Root "integrity_admin.py"
$Dist = Join-Path $Root "dist"
$LauncherDist = Join-Path $Dist "launcher-build"
$NativeDist = Join-Path $Dist "nuitka-launcher"
$ReleaseRoot = Join-Path $Root "release\Oniflow"
$PortableRuntime = Join-Path $ReleaseRoot "work\python-runtime"
$LauncherSource = Join-Path $Root "oniflow_launcher.py"
$IconPath = Join-Path $Root "assets\oniflow.ico"
$ReleaseDocuments = @(
    "VERSION",
    "HELP.md",
    "EULA.md",
    "PRIVACY.md",
    "THIRD_PARTY_NOTICES.md",
    "GPL-3.0.txt",
    "UPDATE_POLICY.md",
    "DISTRIBUTION_SECURITY.md",
    "RELEASE_CHECKLIST.md"
)

if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction Stop).Source
    $DependencySitePackages = (& $Python -c "import sysconfig; print(sysconfig.get_paths()['purelib'])").Trim()
    Write-Host "Using current Python runtime: $Python"
}
if (-not (Test-Path $IntegrityAdmin)) {
    throw "Owner-only integrity_admin.py is missing. Keep it local and outside public GitHub before building a signed release."
}
$BasePython = (& $Python -c "import sys; print(sys.base_prefix)").Trim()
if (-not (Test-Path (Join-Path $BasePython "python.exe"))) { throw "Base Python runtime is missing." }
$PythonVersion = (& $Python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
if ($PythonVersion -ne "3.10") {
    throw "Oniflow must be built with Python 3.10. Found Python $PythonVersion at $Python."
}
if ($SkipLauncherBuild) {
    if (-not (Test-Path (Join-Path $ReleaseRoot "Oniflow.exe"))) {
        throw "Cannot skip launcher build because release\\Oniflow\\Oniflow.exe is missing."
    }
} else {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $LauncherDist
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $NativeDist
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $ReleaseRoot
    New-Item -ItemType Directory -Force $ReleaseRoot | Out-Null
    if ($NativeLauncher) {
        & $Python -m pip show nuitka *> $null
        if ($LASTEXITCODE -ne 0) { throw "Nuitka is missing. Run setup_native_build.ps1 first." }
        New-Item -ItemType Directory -Force $NativeDist | Out-Null
        & $Python -m nuitka --mode=onefile --windows-console-mode=disable --assume-yes-for-downloads `
            --output-dir=$NativeDist --output-filename=Oniflow.exe `
            --windows-icon-from-ico=$IconPath $LauncherSource
        if ($LASTEXITCODE -ne 0) { throw "Native Oniflow launcher build failed." }
        Copy-Item -Force (Join-Path $NativeDist "Oniflow.exe") (Join-Path $ReleaseRoot "Oniflow.exe")
    } else {
        & $Python -m pip show pyinstaller *> $null
        if ($LASTEXITCODE -ne 0) { throw "PyInstaller is missing. Install it before creating a standard release." }
        & $Python -m PyInstaller --noconfirm --clean --windowed --name Oniflow --distpath $LauncherDist --icon $IconPath $LauncherSource
        if ($LASTEXITCODE -ne 0) { throw "Oniflow launcher build failed. Close any running portable Oniflow instance and try again." }
        Copy-Item -Recurse -Force (Join-Path $LauncherDist "Oniflow\*") $ReleaseRoot
    }
}

if (-not $SkipRuntimeCopy) {
    New-Item -ItemType Directory -Force (Join-Path $ReleaseRoot "work\GMFSS_Fortuna") | Out-Null
    robocopy (Join-Path $Root "work\GMFSS_Fortuna") (Join-Path $ReleaseRoot "work\GMFSS_Fortuna") /E /XD ".git" "__pycache__" "temp" "vid_out" "train_log" "train_log_live" /XF "*.pyc" "*.pyo" | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "Failed to copy the GMFSS backend." }
    New-Item -ItemType Directory -Force $PortableRuntime | Out-Null
    robocopy $BasePython $PortableRuntime /E /XD "__pycache__" "site-packages" "venv" /XF "*.pyc" "*.pyo" | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "Failed to copy the standalone Python runtime." }
    New-Item -ItemType Directory -Force (Join-Path $PortableRuntime "Lib\site-packages") | Out-Null
    $PortableSitePackages = Join-Path $PortableRuntime "Lib\site-packages"
    Copy-Item -Path (Join-Path $DependencySitePackages "*") -Destination $PortableSitePackages -Recurse -Force
}
$SitePackages = Join-Path $PortableRuntime "Lib\site-packages"
$PrunedRuntimePackages = @(
    "PyInstaller",
    "pyinstaller-*",
    "nuitka",
    "Nuitka-*",
    "ordered_set*",
    "zstandard*",
    "tensorboard",
    "tensorboard-*",
    "matplotlib",
    "matplotlib-*",
    "imageio_ffmpeg",
    "imageio_ffmpeg-*",
    "absl",
    "absl-*",
    "cyclonedx",
    "cyclonedx-*",
    "cryptography",
    "cryptography-*",
    "fontTools",
    "fonttools-*",
    "fsspec",
    "fsspec-*",
    "google",
    "grpc",
    "grpcio-*",
    "jinja2",
    "jinja2-*",
    "networkx",
    "networkx-*",
    "pygments",
    "pygments-*",
    "playwright",
    "playwright-*",
    "rawpy",
    "rawpy-*",
    "rich",
    "rich-*",
    "skimage",
    "scikit_image-*",
    "sympy",
    "sympy-*",
    "werkzeug",
    "werkzeug-*",
    "pip",
    "pip-*",
    "setuptools",
    "setuptools-*",
    # Never used by Oniflow; they came with the build computer's Python. gallery_dl is GPL.
    # Keep mpmath: the GTX 10-series PyTorch build needs it through sympy.
    "_cffi_backend*",
    "_pyinstaller_hooks_contrib",
    "_soundfile*",
    "_yaml",
    "altgraph*",
    "annotated_doc*",
    "annotated_types*",
    "antlr4*",
    "anyio*",
    "beautifulsoup4-*",
    "blinker*",
    "bs4",
    "cffi*",
    "click*",
    "cloudpickle*",
    "dateutil",
    "demucs*",
    "dora*",
    "dotenv",
    "einops*",
    "fastapi*",
    "flask*",
    "gallery_dl*",
    "gdown*",
    "greenlet*",
    "h11*",
    "httptools*",
    "isympy.py",
    "itsdangerous*",
    "julius*",
    "lameenc*",
    "markupsafe*",
    "omegaconf*",
    "openunmix*",
    "ordlookup",
    "pandas*",
    "pefile*",
    "peutils.py",
    "pycparser*",
    "pydantic*",
    "pydevd_plugins",
    "pyee*",
    "pysocks-*",
    "python_dateutil-*",
    "python_dotenv-*",
    "pytz*",
    "pywin32_ctypes-*",
    "pyyaml-*",
    "retrying*",
    "socks.py",
    "sockshandler.py",
    "soundfile*",
    "soupsieve*",
    "starlette*",
    "submitit*",
    "torchaudio*",
    "treetable*",
    "typing_inspection*",
    "tzdata*",
    "uvicorn*",
    "watchfiles*",
    "websockets*",
    "wheel*",
    "win32ctypes",
    "yaml"
)
foreach ($PackagePattern in $PrunedRuntimePackages) {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $SitePackages $PackagePattern)
}
if (-not $SkipRuntimePrune) {
$PrunedRuntimePaths = @(
    (Join-Path $PortableRuntime "include"),
    (Join-Path $PortableRuntime "Lib\site-packages\torch\include"),
    (Join-Path $PortableRuntime "Lib\site-packages\torch\share"),
    (Join-Path $PortableRuntime "Lib\site-packages\torch\test"),
    (Join-Path $PortableRuntime "Lib\site-packages\torch\utils\tensorboard")
)
foreach ($RuntimePath in $PrunedRuntimePaths) {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $RuntimePath
}
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $SitePackages "skvideo\datasets\data")
Get-ChildItem -Path $SitePackages -Recurse -Force -File -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -like "*.dll.a" -or
        $_.Extension -in @(".lib", ".h", ".hpp", ".pxd", ".pyx", ".whl")
    } |
    Remove-Item -Force
}
Copy-Item -Force (Join-Path $Root "anime_vfi.py") (Join-Path $ReleaseRoot "anime_vfi.py")
Copy-Item -Force (Join-Path $Root "anime_vfi_gui.py") (Join-Path $ReleaseRoot "anime_vfi_gui.py")
Copy-Item -Force (Join-Path $Root "offline_license.py") (Join-Path $ReleaseRoot "offline_license.py")
Copy-Item -Force (Join-Path $Root "runtime_security.py") (Join-Path $ReleaseRoot "runtime_security.py")
Copy-Item -Force (Join-Path $Root "onicaption.py") (Join-Path $ReleaseRoot "onicaption.py")
Copy-Item -Force (Join-Path $Root "config.json") (Join-Path $ReleaseRoot "config.json")
Copy-Item -Force (Join-Path $Root "activation_config.json") (Join-Path $ReleaseRoot "activation_config.json")
Copy-Item -Force (Join-Path $Root "update_config.json") (Join-Path $ReleaseRoot "update_config.json")
New-Item -ItemType Directory -Force (Join-Path $ReleaseRoot "assets") | Out-Null
Copy-Item -Force (Join-Path $Root "assets\oniflow-logo.png") (Join-Path $ReleaseRoot "assets\oniflow-logo.png")
Copy-Item -Force (Join-Path $Root "assets\oniflow.ico") (Join-Path $ReleaseRoot "assets\oniflow.ico")
Copy-Item -Force (Join-Path $Root "assets\offline-license-public.json") (Join-Path $ReleaseRoot "assets\offline-license-public.json")
# After Effects panel: Settings > Application copies it into the user's CEP folder.
$ReleaseExtension = Join-Path $ReleaseRoot "ae-extension"
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $ReleaseExtension
Copy-Item -Recurse -Force (Join-Path $Root "ae-extension") $ReleaseExtension
# The OniCaption panel, and the program that starts its Python (from Python 3.10's venv module).
$ReleaseCaptions = Join-Path $ReleaseRoot "onicaption-extension"
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $ReleaseCaptions
Copy-Item -Recurse -Force (Join-Path $Root "onicaption-extension") $ReleaseCaptions
Copy-Item -Force (Join-Path $Root "assets\python-venv.exe") (Join-Path $ReleaseRoot "assets\python-venv.exe")
# The Oniflow Ramp effect for After Effects, built from ae-plugin (cargo build --release, then copied
# to its plugin folder; ae-plugin\tools\own_runtime.py puts onnxruntime.dll and its C++ runtime there). Settings > Application links After Effects to it.
$EffectBuild = Join-Path (Split-Path -Parent $Root) "oniflow-ramp-target\plugin"
$ReleaseEffect = Join-Path $ReleaseRoot "ae-effect"
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $ReleaseEffect
New-Item -ItemType Directory -Force $ReleaseEffect | Out-Null
foreach ($Name in "OniflowRamp.aex", "onnxruntime.dll", "DirectML.dll", "rife425.onnx", "rife425-blur.onnx",
    "msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll") {
    Copy-Item -Force (Join-Path $EffectBuild $Name) $ReleaseEffect
}
Copy-Item -Recurse -Force (Join-Path $Root "ae-plugin\licenses") $ReleaseEffect
$ReleaseConfigPath = Join-Path $ReleaseRoot "config.json"
$ReleaseConfig = Get-Content $ReleaseConfigPath -Raw | ConvertFrom-Json
# Every engine profile (GMFSS, RIFE 4.25, RIFE 4.6) runs on the bundled runtime.
foreach ($Profile in $ReleaseConfig.PSObject.Properties) {
    if ($Profile.Value.PSObject.Properties.Name -contains "command") {
        $Profile.Value.command[0] = "{project_root}\work\python-runtime\python.exe"
    }
}
$ReleaseConfigJson = $ReleaseConfig | ConvertTo-Json -Depth 20
[System.IO.File]::WriteAllText($ReleaseConfigPath, $ReleaseConfigJson, [System.Text.UTF8Encoding]::new($false))
$ProtectedPythonFiles = @("anime_vfi.py", "anime_vfi_gui.py", "offline_license.py", "onicaption.py", "runtime_security.py")
foreach ($ProtectedFile in $ProtectedPythonFiles) {
    $SourcePath = Join-Path $ReleaseRoot $ProtectedFile
    $BytecodePath = [System.IO.Path]::ChangeExtension($SourcePath, ".pyc")
    & (Join-Path $PortableRuntime "python.exe") -c "import py_compile; py_compile.compile(r'$SourcePath', cfile=r'$BytecodePath', doraise=True)"
    if ($LASTEXITCODE -ne 0) { throw "Failed to protect $ProtectedFile." }
    Remove-Item -Force $SourcePath
}
foreach ($Document in $ReleaseDocuments) {
    Copy-Item -Force (Join-Path $Root $Document) (Join-Path $ReleaseRoot $Document)
}
New-Item -ItemType Directory -Force (Join-Path $ReleaseRoot "tools") | Out-Null
# Copy only when different: a running ffmpeg (an After Effects panel job, say) locks the file.
foreach ($Tool in @("ffmpeg", "ffprobe")) {
    $ToolSource = Join-Path $Root "tools\$Tool.exe"
    # GPL builds bring duties Oniflow does not meet, so only the LGPL build may be shipped.
    if (-not (Test-Path $ToolSource) -or ((& $ToolSource -version) -match "--enable-(gpl|nonfree)")) {
        throw "tools\$Tool.exe must be the LGPL build of FFmpeg."
    }
    $ToolTarget = Join-Path $ReleaseRoot "tools\$Tool.exe"
    if (-not (Test-Path $ToolTarget) -or (Get-FileHash $ToolSource).Hash -ne (Get-FileHash $ToolTarget).Hash) {
        Copy-Item -Force $ToolSource $ToolTarget
    }
}
Copy-Item -Force (Join-Path $Root "tools\ffmpeg-LICENSE.txt"), (Join-Path $Root "tools\ffmpeg-README.txt") (Join-Path $ReleaseRoot "tools")
$PreviousBytecodeSetting = $env:PYTHONDONTWRITEBYTECODE
$env:PYTHONDONTWRITEBYTECODE = "1"
& (Join-Path $PortableRuntime "python.exe") -c "import cv2, numpy, skvideo.io, torch; print('Standalone runtime OK:', torch.__version__, torch.cuda.is_available())"
$env:PYTHONDONTWRITEBYTECODE = $PreviousBytecodeSetting
if ($LASTEXITCODE -ne 0) { throw "Standalone runtime validation failed." }
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $ReleaseRoot "logs")
Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $ReleaseRoot "user_settings.json")
Get-ChildItem -Path $ReleaseRoot -Directory -Recurse -Force -Filter "__pycache__" |
    Remove-Item -Recurse -Force
if ($SignFiles) {
    & (Join-Path $Root "sign_oniflow.ps1") -Paths @((Join-Path $ReleaseRoot "Oniflow.exe"))
}
& $Python $IntegrityAdmin $ReleaseRoot
if ($LASTEXITCODE -ne 0) { throw "Signed integrity manifest creation failed." }
& $Python (Join-Path $Root "release_audit.py") $ReleaseRoot
if ($LASTEXITCODE -ne 0) { throw "Release security audit failed." }
Write-Host "Portable release created at release\Oniflow"
