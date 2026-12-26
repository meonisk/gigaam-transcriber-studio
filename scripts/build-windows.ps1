$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..')
if (-not (Get-Command cmake -ErrorAction SilentlyContinue)) {
    $locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    $vs = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.CMake.Project -property installationPath
    if (-not $vs) { throw 'Install CMake or the Visual Studio C++ CMake tools.' }
    $env:PATH = "$vs\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin;$env:PATH"
}
$env:TRANSCRIBE_CMAKE_ARGS = '-DGGML_NATIVE=OFF'
npm.cmd run tauri build -- --no-bundle -- --locked
if ($LASTEXITCODE) { throw 'Tauri build failed' }
$metadata = cargo metadata --format-version 1 --manifest-path src-tauri/Cargo.toml --no-deps | ConvertFrom-Json
$target = Join-Path $metadata.target_directory 'release'
$out = (New-Item -ItemType Directory -Force 'release/windows-x64').FullName
$files = @('gigaam-transcriber.exe','DirectML.dll','onnxruntime_providers_cuda.dll','onnxruntime_providers_shared.dll')
foreach ($file in $files) {
    [System.IO.File]::Copy((Join-Path $target $file), (Join-Path $out $file), $true)
}
Copy-Item -LiteralPath 'LICENSE','README.md' -Destination $out -Force
$version = (Get-Content 'package.json' -Raw | ConvertFrom-Json).version
$archive = Join-Path $PWD "release/gigaam-transcriber_${version}_windows-x64.zip"
# Use a fixed list so portable user data and model weights never enter release archives.
Compress-Archive -LiteralPath (($files + @('LICENSE','README.md')) | ForEach-Object {Join-Path $out $_}) -DestinationPath $archive -Force
Get-Item -LiteralPath $archive
