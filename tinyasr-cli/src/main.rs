// SPDX-License-Identifier: GPL-3.0-or-later
use flate2::read::GzDecoder;
use serde_json::{Value, json};
use std::fs::File;
use std::io::{self, BufRead, Read, Write};
use std::time::Instant;
use tinyasr::{Event, Files, Models, Options, Session, Transcription, Word};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn unpack(file: std::ffi::OsString, limit: u64) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    GzDecoder::new(File::open(file)?)
        .take(limit + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > limit {
        return Err("unpacked model exceeds limit".into());
    }
    Ok(bytes)
}

fn piece(words: &[Word], draft: bool) -> Value {
    let mut text = String::new();
    for word in words {
        if !word.join && !text.is_empty() {
            text.push(' ');
        }
        text.push_str(&word.text);
    }
    json!({
        "text": text.trim(), "draft": draft,
        "start": words.first().map_or(0.0, |w| w.start),
        "end": words.last().map_or(0.0, |w| w.end),
    })
}

fn changes(events: Vec<Event>) -> Vec<Value> {
    events
        .into_iter()
        .filter_map(|event| match event {
            Event::Commit(words) => Some(piece(&words, false)),
            Event::Partial { mut open, tail } => {
                open.extend(tail);
                Some(piece(&open, true))
            }
            // Replace is only emitted when an optional paragraph model is bound.
            _ => None,
        })
        .collect()
}

fn reply(value: Value) -> Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{value}")?;
    out.flush()?;
    Ok(())
}

fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let usage = "tinyasr-cli MODEL.tzf.gz silero_vad.onnx.gz";
    let mut models = Models::load(Files {
        asr: &unpack(args.next().ok_or(usage)?, 96 << 20)?,
        vad: &unpack(args.next().ok_or(usage)?, 8 << 20)?,
    })?;
    models.set_threads(std::thread::available_parallelism().map_or(1, |n| n.get().min(4)));
    reply(json!({"languages": models.langs()}))?;
    let mut input = io::stdin().lock();
    let mut session: Option<Session<'_>> = None;
    loop {
        let mut line = String::new();
        if input.read_line(&mut line)? == 0 {
            return Ok(());
        }
        let mut fields = line.split_whitespace();
        let cmd = fields.next().ok_or("missing command")?;
        let n: usize = fields.next().ok_or("missing length")?.parse()?;
        let languages: Vec<&str> = fields.collect();
        if n > 16000 * 120 || languages.iter().any(|lang| !models.langs().contains(lang)) {
            return Err("invalid length or language for this pack".into());
        }
        let mut bytes = vec![0; n * 4];
        input.read_exact(&mut bytes)?;
        let pcm: Vec<_> = bytes
            .chunks_exact(4)
            .map(|s| f32::from_le_bytes(s.try_into().unwrap()))
            .collect();
        let updates = match cmd {
            "file" => {
                session = None;
                Transcription::new(&models, &pcm, &languages, tinyasr::DEFAULT_BEAM)
                    .map(|words| piece(&words, false))
                    .collect()
            }
            "start" => {
                let clock = Instant::now();
                let options = Options {
                    start_lang: languages.first().copied().unwrap_or("ru").into(),
                    clock: Some(Box::new(move || clock.elapsed().as_secs_f64())),
                    ..Options::default()
                };
                session = Some(Session::new(&models, &languages, options));
                vec![]
            }
            "push" => changes(session.as_mut().ok_or("start required")?.push(&pcm)),
            "finish" => changes(session.take().ok_or("start required")?.finish()),
            "cancel" => {
                session = None;
                vec![]
            }
            _ => return Err("unknown command".into()),
        };
        reply(json!({"updates": updates}))?;
    }
}

fn main() {
    if let Err(error) = run() {
        let _ = reply(json!({"error": error.to_string()}));
        std::process::exit(1);
    }
}
