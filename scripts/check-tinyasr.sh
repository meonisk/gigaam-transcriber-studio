#!/usr/bin/env bash
# Only use a fresh extraction. The published archive stays free of sample audio and weights.
set -euo pipefail
root=${1:?Supply the path to the freshly unpacked Linux GigaAM-Portable folder}
bin="$root/runtime/usr/bin"
test -f "$root/portable.flag" && test -x "$bin/tinyasr-cli" || exit 1
metadata=src-tauri/src/asr/tinyasr.json
revision=$(jq -er '.revision' "$metadata")
pack=en-ru-uk
dir="$root/models/tinyasr-$pack"
mkdir "$dir"
fetch() {
  local file=$1 digest=$2
  curl -fsSL --retry 4 --max-time 180 \
    "https://huggingface.co/TelegramMessenger/TinyASR/resolve/$revision/models/$file" -o "$dir/$file"
  printf '%s  %s\n' "$digest" "$dir/$file" | sha256sum --check
}
fetch "$pack.tzf.gz" "$(jq -er --arg pack "$pack" '.packs[] | select(.pack == $pack) | .sha256' "$metadata")"
fetch silero_vad.onnx.gz "$(jq -er '.vad.sha256' "$metadata")"
export GIGAAM_SMOKE_LANGUAGE=en GIGAAM_SMOKE_WAV="$dir/speech.wav"
espeak-ng -v en-us -s 135 -w "$GIGAAM_SMOKE_WAV" \
  'Hello, this is a test of speech recognition. Now we are checking the microphone. We are using a small model to write the words.'
testbin=$(cargo test --manifest-path src-tauri/Cargo.toml --release --lib --locked \
  --features tauri/custom-protocol --no-run --message-format=json |
  jq -r 'select(.reason=="compiler-artifact" and .target.name=="gigaam_transcriber_lib" and .profile.test and .executable!=null) | .executable')
install -m755 "$testbin" "$bin/tinyasr-test"
"$bin/tinyasr-test" tinyasr_speech --ignored --nocapture
