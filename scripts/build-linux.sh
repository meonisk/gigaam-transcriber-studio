#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
[[ "$(uname -s)-$(uname -m)" == Linux-x86_64 ]] || { echo "Use an x86_64 Linux host." >&2; exit 1; }
export TRANSCRIBE_CMAKE_ARGS="${TRANSCRIBE_CMAKE_ARGS:--DGGML_NATIVE=OFF}"
node scripts/build-tinyasr.mjs
npm run tauri build -- --no-bundle -- --locked
name=gigaam-transcriber
version=$(node -p "require('./package.json').version")
target=$(cargo metadata --format-version 1 --manifest-path src-tauri/Cargo.toml --no-deps | node -p "JSON.parse(require('fs').readFileSync(0)).target_directory")
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
pkg="$stage/pkg"
lib="$pkg/usr/lib/$name"
mkdir -p "$lib" "$pkg"/{DEBIAN,usr/bin,usr/share/{applications,icons/hicolor/32x32/apps,doc/"$name"}} release
install -m755 "$target/release/$name" "$lib/"
install -m755 build/tinyasr/release/tinyasr-cli "$lib/"
strip --strip-unneeded "$lib/$name"
# The statically linked ORT loader searches for both providers next to the executable.
for provider in shared cuda; do
  install -m644 "$target/release/libonnxruntime_providers_${provider}.so" "$lib/"
done
if ldd "$lib/$name" | grep -q 'not found'; then ldd "$lib/$name"; exit 1; fi
# ONNX Runtime resolves provider libraries relative to the invocation path.
# A symlink in /usr/bin would make CUDA silently fall back to CPU.
cat >"$pkg/usr/bin/$name" <<'EOF'
#!/bin/sh
exec /usr/lib/gigaam-transcriber/gigaam-transcriber "$@"
EOF
chmod 755 "$pkg/usr/bin/$name"
install -m644 src-tauri/icons/icon.png "$pkg/usr/share/icons/hicolor/32x32/apps/$name.png"
install -m644 LICENSE "$pkg/usr/share/doc/$name/copyright"
install -m644 README.md "$pkg/usr/share/doc/$name/"
install -m644 build/tinyasr/{TinyASR-LICENSE.txt,tinyasr-source.tar.gz} "$pkg/usr/share/doc/$name/"
cat >"$pkg/usr/share/applications/$name.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=GigaAM Transcriber
Comment=Local speech transcription and dictation
Exec=$name
Icon=$name
Terminal=false
Categories=AudioVideo;Audio;Utility;
EOF
mkdir "$stage/debian"
touch "$stage/debian/control"
deps=$(cd "$stage" && dpkg-shlibdeps -O "$lib/$name" | sed -n 's/^shlibs:Depends=//p')
test -n "$deps"
cat >"$pkg/DEBIAN/control" <<EOF
Package: $name
Version: $version
Section: sound
Priority: optional
Architecture: amd64
Maintainer: GigaAM Transcriber Studio <noreply@users.noreply.github.com>
Depends: $deps, libayatana-appindicator3-1, pulseaudio-utils, xdotool, xdg-utils, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good
Recommends: wtype
Description: Offline speech transcription, live captions and keyboard dictation
EOF
dpkg-deb --build --root-owner-group -Zxz -z3 "$pkg" "release/${name}_${version}_amd64.deb"
dpkg-deb --info "release/${name}_${version}_amd64.deb"
"$lib/$name" --help

# Use Tauri's GTK/WebKit runtime as an ordinary directory. No FUSE mount or
# desktop registration is needed on the destination machine.
NO_STRIP=true APPIMAGE_EXTRACT_AND_RUN=1 npm run tauri bundle -- --ci --bundles appimage
bash scripts/package-linux-portable.sh "$target/release" "$version"
