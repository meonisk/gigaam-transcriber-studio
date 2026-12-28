use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use std::io::Write;
use std::path::Path;
use zip::write::SimpleFileOptions;
use zip::ZipWriter;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TranscriptSegment {
    pub id: String,
    pub start: f64,
    pub end: f64,
    pub text: String,
    pub speaker: Option<String>,
}

pub fn export_transcript(
    segments: &[TranscriptSegment],
    format: &str,
    output_path: &Path,
) -> Result<()> {
    match format.to_lowercase().as_str() {
        "txt" => {
            let content = render_txt(segments);
            std::fs::write(output_path, content)?;
        }
        "srt" => {
            let content = render_srt(segments);
            std::fs::write(output_path, content)?;
        }
        "json" => {
            let content = serde_json::to_string_pretty(segments)?;
            std::fs::write(output_path, content)?;
        }
        "docx" => {
            write_docx(segments, output_path)?;
        }
        other => return Err(anyhow!("Unsupported export format: {}", other)),
    }
    Ok(())
}

fn format_ts_txt(sec: f64) -> String {
    let total = sec.max(0.0) as u64;
    let h = total / 3600;
    let m = (total % 3600) / 60;
    let s = total % 60;
    if h > 0 {
        format!("{:02}:{:02}:{:02}", h, m, s)
    } else {
        format!("{:02}:{:02}", m, s)
    }
}

fn format_ts_srt(sec: f64) -> String {
    let ms_total = (sec.max(0.0) * 1000.0).round() as u64;
    let h = ms_total / 3_600_000;
    let m = (ms_total % 3_600_000) / 60_000;
    let s = (ms_total % 60_000) / 1000;
    let ms = ms_total % 1000;
    format!("{:02}:{:02}:{:02},{:03}", h, m, s, ms)
}

fn render_txt(segments: &[TranscriptSegment]) -> String {
    segments
        .iter()
        .map(|s| {
            let spk = s
                .speaker
                .as_deref()
                .filter(|v| !v.is_empty())
                .map(|v| format!("[{}] ", v))
                .unwrap_or_default();
            format!(
                "[{} - {}] {}{}",
                format_ts_txt(s.start),
                format_ts_txt(s.end),
                spk,
                s.text.trim()
            )
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn render_srt(segments: &[TranscriptSegment]) -> String {
    segments
        .iter()
        .enumerate()
        .map(|(i, s)| {
            let spk = s
                .speaker
                .as_deref()
                .filter(|v| !v.is_empty())
                .map(|v| format!("{}: ", v))
                .unwrap_or_default();
            format!(
                "{}\n{} --> {}\n{}{}\n",
                i + 1,
                format_ts_srt(s.start),
                format_ts_srt(s.end),
                spk,
                s.text.trim()
            )
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn xml_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&apos;")
}

fn write_docx(segments: &[TranscriptSegment], output_path: &Path) -> Result<()> {
    let file = std::fs::File::create(output_path)?;
    let mut zip = ZipWriter::new(file);
    let opts = SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);

    zip.start_file("[Content_Types].xml", opts)?;
    zip.write_all(
        br#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"#,
    )?;

    zip.start_file("_rels/.rels", opts)?;
    zip.write_all(
        br#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"#,
    )?;

    let mut body = String::from(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>"#,
    );

    for seg in segments {
        let ts = format!(
            "[{} - {}] ",
            format_ts_txt(seg.start),
            format_ts_txt(seg.end)
        );
        let spk = seg
            .speaker
            .as_deref()
            .filter(|v| !v.is_empty())
            .map(|v| format!("{}: ", v))
            .unwrap_or_default();
        body.push_str(&format!(
            r#"<w:p><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{}{}</w:t></w:r><w:r><w:t xml:space="preserve">{}</w:t></w:r></w:p>"#,
            xml_escape(&ts),
            xml_escape(&spk),
            xml_escape(seg.text.trim())
        ));
    }

    body.push_str(r#"  </w:body></w:document>"#);

    zip.start_file("word/document.xml", opts)?;
    zip.write_all(body.as_bytes())?;
    zip.finish()?;
    Ok(())
}
