use super::{catalog, Recognition};
use crate::export::TranscriptSegment;
use anyhow::{bail, ensure, Context, Result};
use serde::Deserialize;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use uuid::Uuid;

#[derive(Deserialize)]
struct Update {
    text: String,
    start: f64,
    end: f64,
    draft: bool,
}

impl Update {
    fn segment(self, offset: f64, limit: f64) -> TranscriptSegment {
        let start = (offset + self.start).clamp(offset, limit);
        TranscriptSegment {
            id: Uuid::new_v4().to_string(),
            start,
            end: (offset + self.end).clamp(start, limit),
            text: self.text,
            speaker: None,
        }
    }
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct Reply {
    error: Option<String>,
    languages: Vec<String>,
    updates: Vec<Update>,
}

// Keep weights resident between utterances. Only the installed sibling
// executable is trusted; no PATH lookup and no user-controlled command line.
pub struct Tiny {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
    languages: Vec<String>,
}

impl Drop for Tiny {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Tiny {
    pub fn load(spec: &catalog::ModelSpec) -> Result<Self> {
        let cli = std::env::current_exe()?
            .with_file_name(format!("tinyasr-cli{}", std::env::consts::EXE_SUFFIX));
        let mut cmd = Command::new(&cli);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        let dir = catalog::model_dir(&spec.id);
        let mut child = cmd
            .args(spec.files.iter().map(|f| dir.join(&f.filename)))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .with_context(|| {
                format!(
                    "Не удалось запустить TinyASR. Проверьте файл {}",
                    cli.display()
                )
            })?;
        let mut engine = Self {
            input: child.stdin.take().context("TinyASR stdin")?,
            output: BufReader::new(child.stdout.take().context("TinyASR stdout")?),
            child,
            languages: vec![],
        };
        engine.languages = engine.read()?.languages;
        ensure!(
            !engine.languages.is_empty(),
            "TinyASR не вернул языки пакета"
        );
        Ok(engine)
    }

    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    fn read(&mut self) -> Result<Reply> {
        let mut line = String::new();
        ensure!(
            self.output.read_line(&mut line)? > 0,
            "Работа процесса TinyASR прервана"
        );
        let reply: Reply = serde_json::from_str(&line).context("Неверный ответ TinyASR")?;
        if let Some(message) = reply.error {
            bail!("TinyASR: {message}");
        }
        Ok(reply)
    }

    fn request(&mut self, command: &str, pcm: &[f32], language: &str) -> Result<Vec<Update>> {
        ensure!(
            language.is_empty() || self.languages.iter().any(|l| l == language),
            "Этот язык не входит в пакет TinyASR"
        );
        let mut bytes = format!("{command} {} {language}\n", pcm.len()).into_bytes();
        bytes.reserve(pcm.len() * 4);
        for sample in pcm {
            bytes.extend_from_slice(&sample.to_le_bytes());
        }
        self.input
            .write_all(&bytes)
            .context("Ошибка передачи звука в TinyASR")?;
        self.input.flush()?;
        Ok(self.read()?.updates)
    }

    pub fn file(
        &mut self,
        pcm: &[f32],
        options: &Recognition,
        start: f64,
        end: f64,
    ) -> Result<Vec<TranscriptSegment>> {
        Ok(self
            .request("file", pcm, &options.language)?
            .into_iter()
            .filter(|update| !update.text.is_empty())
            .map(|update| update.segment(start, end))
            .collect())
    }
}

// Bound each audio write and keep the sample clock across pause/resume.
#[derive(Default)]
pub struct Stream {
    offset: usize,
    started: bool,
}

impl Stream {
    pub fn feed(
        &mut self,
        cli: &mut Tiny,
        pcm: &[f32],
        options: &Recognition,
        cursor: usize,
        finish: bool,
        mut publish: impl FnMut(TranscriptSegment, bool),
    ) -> Result<()> {
        if !self.started && !pcm.is_empty() {
            cli.request("start", &[], &options.language)?;
            self.started = true;
        }
        let mut send = |change: Update| {
            let draft = change.draft;
            publish(
                change.segment(self.offset as f64 / 16000.0, cursor as f64 / 16000.0),
                draft,
            );
        };
        for chunk in pcm.chunks(3200) {
            cli.request("push", chunk, "")?
                .into_iter()
                .for_each(&mut send);
        }
        if finish && self.started {
            for change in cli.request("finish", &[], "")? {
                if !change.draft {
                    send(change);
                }
            }
            self.offset = cursor;
            self.started = false;
        }
        Ok(())
    }

    pub fn cancel(&mut self, cli: &mut Tiny) {
        if self.started {
            let _ = cli.request("cancel", &[], "");
            self.started = false;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_times_after_resume() {
        let u = Update {
            start: 0.4,
            end: 3.04,
            draft: false,
            text: "ok".into(),
        };
        let part = u.segment(6.0, 9.0);
        assert_eq!((part.start, part.end), (6.4, 9.0));
    }

    #[test]
    #[ignore = "Needs the packaged TinyASR executable, en-ru-uk pack and GIGAAM_SMOKE_WAV"]
    fn tinyasr_speech() -> Result<()> {
        let path = std::env::var("GIGAAM_SMOKE_WAV")?;
        let (pcm, _) = crate::audio::decode::decode_to_mono_16k(std::path::Path::new(&path))?;
        let spec = catalog::find_model("tinyasr-en-ru-uk").unwrap();
        let mut cli = Tiny::load(&spec)?;
        assert_eq!(cli.languages, spec.languages);
        let duration = pcm.len() as f64 / 16000.;
        let mut options = Recognition::default();
        assert!(!cli.file(&pcm, &options, 0., duration)?.is_empty());
        options.language = std::env::var("GIGAAM_SMOKE_LANGUAGE").unwrap_or("ru".into());
        let mut stream = Stream::default();
        let mut cursor = 0;
        // Pausing closes the first stream; the next one keeps the audio clock.
        for pass in 0..2 {
            let mut committed = Vec::new();
            let mut draft = false;
            let mut take = |s: TranscriptSegment, preview: bool| {
                if preview {
                    draft |= !s.text.is_empty();
                } else {
                    committed.push(s);
                }
            };
            for chunk in pcm.chunks(1600) {
                cursor += chunk.len();
                stream.feed(&mut cli, chunk, &options, cursor, false, &mut take)?;
            }
            stream.feed(&mut cli, &[], &options, cursor, true, take)?;
            assert!(draft && !committed.is_empty());
            for segment in committed {
                println!("{} - {} {}", segment.start, segment.end, segment.text);
                assert!(segment.start >= pass as f64 * duration);
                assert!(segment.end <= cursor as f64 / 16000.);
                assert!(segment.start <= segment.end);
            }
        }
        stream.feed(
            &mut cli,
            &pcm[..1600],
            &options,
            cursor + 1600,
            false,
            |_, _| {},
        )?;
        stream.cancel(&mut cli);
        assert!(!stream.started);
        assert!(cli.file(&[0.; 16000], &options, 0., 1.)?.is_empty());
        Ok(())
    }
}
