$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..')
if (-not (Get-Command cmake -ErrorAction SilentlyContinue)) {
    $locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    $vs = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.CMake.Project -property installationPath
    if (-not $vs) { throw 'Install CMake or the Visual Studio C++ CMake tools.' }
    $env:PATH = "$vs\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin;$env:PATH"
}
$env:TRANSCRIBE_CMAKE_ARGS = '-DGGML_NATIVE=OFF'
node scripts/build-tinyasr.mjs
if ($LASTEXITCODE) { throw 'TinyASR CLI build failed' }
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
$tiny = @('tinyasr-cli.exe','TinyASR-LICENSE.txt','tinyasr-source.tar.gz')
Copy-Item -LiteralPath 'build/tinyasr/release/tinyasr-cli.exe','build/tinyasr/TinyASR-LICENSE.txt','build/tinyasr/tinyasr-source.tar.gz' -Destination $out -Force
$version = (Get-Content 'package.json' -Raw | ConvertFrom-Json).version
Copy-Item -LiteralPath 'scripts/portable.flag' -Destination $out -Force

# Populate only from the package manifest. $out may already contain the user's data.
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = Join-Path $PWD "release/gigaam-transcriber_${version}_windows-x64-portable.zip"
$zipTemp = $archive + '.tmp-' + [Guid]::NewGuid().ToString('N')
$zip = [IO.Compression.ZipFile]::Open($zipTemp, [IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($file in $files + $tiny + @('LICENSE','README.md','portable.flag')) {
        [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, (Join-Path $out $file), "GigaAM-Portable/$file")
    }
    foreach ($dir in 'models','transcripts','profile') {
        [void]$zip.CreateEntry("GigaAM-Portable/$dir/")
    }
} finally { $zip.Dispose() }
Move-Item -LiteralPath $zipTemp -Destination $archive -Force

# Use Tauri's standard per-user installer with the same DLLs as the ZIP.
# portable.flag is intentionally absent from installer resources.
$resources = @{}
foreach ($file in $tiny + @('DirectML.dll','onnxruntime_providers_cuda.dll','onnxruntime_providers_shared.dll','LICENSE','README.md')) {
    $resources[(Join-Path $out $file)] = $file
}
$bundle = @{
    bundle = @{
        resources = $resources
        windows = @{
            nsis = @{
                installMode = 'currentUser'
                languages = @('English','Russian')
            }
        }
    }
}
$build = (New-Item -ItemType Directory -Force 'build').FullName
$config = Join-Path $build 'nsis-resources.json'
[IO.File]::WriteAllText($config, ($bundle | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
npm.cmd run tauri bundle -- --ci --bundles nsis --config $config
if ($LASTEXITCODE) { throw 'NSIS installer failed' }
$setup = Join-Path $target "bundle\nsis\GigaAM Transcriber_${version}_x64-setup.exe"
$installer = Join-Path $PWD "release/gigaam-transcriber_${version}_windows-x64-setup.exe"
Copy-Item -LiteralPath $setup -Destination $installer -Force
Get-Item -LiteralPath $archive,$installer
