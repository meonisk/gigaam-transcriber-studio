$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$Python = "C:\Users\user\AppData\Roaming\uv\python\cpython-3.11.15-windows-x86_64-none\python.exe"
$VenvDir = Join-Path $ProjectDir ".build-venv"

if (-not (Test-Path -LiteralPath $Python)) {
    $Python = (Get-Command python).Source
}
if (-not (Test-Path -LiteralPath (Join-Path $VenvDir "Scripts\python.exe"))) {
    & $Python -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Could not create build environment." }
}
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
& $VenvPython -m ensurepip --upgrade
if ($LASTEXITCODE -ne 0) { throw "Could not install pip." }
& $VenvPython -m pip install --upgrade pip wheel "setuptools<81"
if ($LASTEXITCODE -ne 0) { throw "Could not update build tools." }
& $VenvPython -m pip install `
    pyinstaller imageio-ffmpeg typer rich PyYAML soundfile "numpy==2.*" `
    silero-vad "onnx==1.19.*" "onnxruntime==1.23.*" onnxscript `
    sherpa-onnx torch torchaudio huggingface_hub requests tqdm
if ($LASTEXITCODE -ne 0) { throw "Could not install project dependencies." }
& $VenvPython -m pip install proc-tap windows-capture pycaw pywin32 comtypes
if ($LASTEXITCODE -ne 0) { throw "Could not install Windows live-capture dependencies." }
& $VenvPython -m pip install --no-build-isolation (Join-Path $ProjectDir "GigaAM")
if ($LASTEXITCODE -ne 0) { throw "Could not install local GigaAM." }
& $VenvPython -m pip install --no-deps -e $ProjectDir
if ($LASTEXITCODE -ne 0) { throw "Could not install desktop application." }
& $VenvPython -m PyInstaller --noconfirm --clean (Join-Path $ProjectDir "GigaAM-Transcriber.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

& $VenvPython -m PyInstaller --noconfirm --clean (Join-Path $ProjectDir "GigaAM-Transcriber-OneFile.spec")
if ($LASTEXITCODE -ne 0) { throw "One-file PyInstaller build failed." }

Write-Host "Built: $ProjectDir\dist\GigaAM Transcriber\GigaAM Transcriber.exe"
Write-Host "Portable: $ProjectDir\dist\GigaAM Transcriber Portable.exe"
