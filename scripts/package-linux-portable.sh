#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
release=${1:?Cargo release directory required}
version=${2:?Version required}
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
base="$stage/GigaAM-Portable"
app="$base/runtime"
bin="$app/usr/bin"
lib="$app/usr/lib"
mkdir -p "$base"/{models,transcripts,profile}
cp -a "$release/bundle/appimage/GigaAM Transcriber.AppDir" "$app"
test -x "$app/AppRun" && test -x "$bin/gigaam-transcriber" || exit 1
install -m755 scripts/start-linux.sh "$base/gigaam-transcriber"
install -m644 scripts/portable.flag README.md LICENSE "$base/"
install -m755 build/tinyasr/release/tinyasr-cli "$bin/"
install -m644 build/tinyasr/{TinyASR-LICENSE.txt,tinyasr-source.tar.gz} "$base/"
for provider in shared cuda; do
  library="libonnxruntime_providers_${provider}.so"
  install -m644 "$release/$library" "$bin/"
  # AppRun launches by basename from usr/. ORT resolves its plugins against
  # that directory, while a direct invocation looks next to the executable.
  ln -s "bin/$library" "$app/usr/$library"
done

# These utilities are invoked on demand by the recording and paste commands.
# They are not discoverable by linuxdeploy's scan of the main binary.
tools=(/usr/bin/{parec,pactl,xdotool,wtype})
install -m755 "${tools[@]}" "$bin/"
# WebKit loads the editor's audio player through GStreamer at runtime.
gst=/usr/lib/x86_64-linux-gnu
plugins=("$gst"/gstreamer-1.0/libgst{app,audioconvert,audiofx,audioresample,audioparsers,autodetect,coreelements,gio,playback,pulseaudio,typefindfunctions,volume,wavparse,flac,ogg,opus,vorbis,mpg123,id3demux,matroska,isomp4}.so)
scanner="$gst/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner"
mkdir -p "$lib/gstreamer-1.0"
install -m644 "${plugins[@]}" "$lib/gstreamer-1.0/"
install -m755 "$scanner" "$bin/"
ldd "${tools[@]}" "${plugins[@]}" "$scanner" | awk '/=> \// { print $1, $3 }' | sort -u >"$stage/libs"
while read -r name src; do
  case "$name" in
    libc.so.*|libm.so.*|ld-linux*|libX11.so.*|libxcb.so.*|libwayland-client.so.*) continue ;;
  esac
  [[ -e "$lib/$name" ]] || install -m644 "$src" "$lib/$name"
done <"$stage/libs"
# Carry the Ubuntu packages' copyright and license notices with the local runtime.
doc="$app/usr/share/doc"
mkdir -p "$doc"
{
  printf '%s\n' pulseaudio-utils xdotool wtype gstreamer1.0-plugins-base gstreamer1.0-plugins-good
  find "$lib" -maxdepth 1 -type f -name '*.so*' -printf '%f\n' | sort -u | awk '{ print "*/" $0 }' |
    xargs -r dpkg-query -S 2>/dev/null | awk -F: '{print $1}' || true
} | sort -u | while read -r pkg; do
  if [[ -f "/usr/share/doc/$pkg/copyright" ]]; then
    install -Dm644 "/usr/share/doc/$pkg/copyright" "$doc/$pkg/copyright"
  fi
done
cp -aL /usr/share/common-licenses "$app/usr/share/"
LD_LIBRARY_PATH="$lib" ldd "$bin"/{parec,pactl,xdotool,wtype,gst-plugin-scanner} \
  "$lib"/gstreamer-1.0/*.so >"$stage/links"
if grep 'not found' "$stage/links"; then exit 1; fi
chmod -R u+rwX,go+rX,go-w "$app"
archive="release/gigaam-transcriber_${version}_linux-x86_64-portable.tar.gz"
tar --owner=0 --group=0 -C "$stage" -czf "$archive" GigaAM-Portable
echo "$archive"
