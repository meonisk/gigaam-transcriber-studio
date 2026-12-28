# tinyasr-cli

Standalone local speech recognition for the INT4 packs from [TelegramMessenger/TinyASR](https://huggingface.co/TelegramMessenger/TinyASR). Uses [tinyasr](https://github.com/dkaraush/tinyasr) 0.1.0. This program is distributed under GPL-3.0-or-later. See LICENSE and the individual dependencies' notices in the bundled source archive.

Build with stable Rust using `cargo build --locked --release`. In the unpacked source archive, add `--offline` to build using the included vendor directory. No model is embedded.

Run `tinyasr-cli en-ru-uk.tzf.gz silero_vad.onnx.gz`. The process prints its supported language codes as JSON. Write a UTF-8 header line with a command, a decimal sample count, and optional language codes separated by spaces. Follow the newline with exactly that many little-endian float32 mono samples at 16000 Hz. Omit language codes for automatic selection within the loaded pack.

* `file 16000 ru` followed by one second of audio returns full-context results.
* `start 0 ru` starts a stream. Use `push 1600` followed by 100 ms of audio repeatedly. `finish 0` commits the tail. `cancel 0` discards it.

Read one JSON line per command. Each update contains text and start and end times in seconds. Drafts replace earlier drafts. A final update clears the draft and adds a committed segment. End stdin to exit.
