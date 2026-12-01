use serde::{Deserialize, Serialize};
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelFile {
    pub filename: String,
    pub url: String,
    pub size_mb: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelSpec {
    pub id: String,
    pub name: String,
    pub family: String,
    pub decoder: String, // "rnnt_advance" | "rnnt" | "ctc" | "vad"
    pub languages: Vec<String>,
    pub punctuation: bool,
    pub streaming: bool,
    pub vram_gb: f32,
    pub total_size_mb: u64,
    pub badge: String,
    pub description: String,
    pub files: Vec<ModelFile>,
    pub downloaded: bool,
    pub local_dir: String,
}

pub fn models_root_dir() -> PathBuf {
    // Portable mode: if the executable's directory is writable, store models next to the .exe
    if let Ok(exe) = std::env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            let portable_dir = exe_dir.join("models");
            if std::fs::create_dir_all(&portable_dir).is_ok() {
                return portable_dir;
            }
        }
    }
    let base = dirs::data_local_dir()
        .or_else(dirs::home_dir)
        .unwrap_or_else(|| PathBuf::from("."));
    base.join("GigaAM-Transcriber").join("models")
}

pub fn model_dir(model_id: &str) -> PathBuf {
    models_root_dir().join(model_id)
}

pub fn is_model_downloaded(spec: &ModelSpec) -> bool {
    let dir = model_dir(&spec.id);
    if !dir.exists() {
        return false;
    }
    spec.files.iter().all(|f| {
        let p = dir.join(&f.filename);
        p.exists() && p.metadata().map(|m| m.len() > 0).unwrap_or(false)
    })
}

pub fn catalog() -> Vec<ModelSpec> {
    let mut models = vec![
        ModelSpec {
            id: "gigaam-v4-e2e-rnnt".into(),
            name: "GigaAM v4 E2E RNN-T (Zapformer)".into(),
            family: "GigaAM v4".into(),
            decoder: "rnnt_advance".into(),
            languages: vec!["RU".into(), "EN".into()],
            punctuation: true,
            streaming: true,
            vram_gb: 2.0,
            total_size_mb: 236,
            badge: "NEW · SOTA RU+EN".into(),
            description: "Новейшая билингвальная модель Сбера (ai-sage/GigaAM-v4) на архитектуре Zapformer. Русский + английский, пунктуация, нормализация, квантование QInt8.".into(),
            files: vec![
                ModelFile {
                    filename: "encoder.int8.onnx".into(),
                    url: "https://huggingface.co/guest363/gigaam-v4-e2e-rnnt-int8-onnx/resolve/main/rnnt_encoder.onnx".into(),
                    size_mb: 230,
                },
                ModelFile {
                    filename: "advance.onnx".into(),
                    url: "https://huggingface.co/guest363/gigaam-v4-e2e-rnnt-int8-onnx/resolve/main/rnnt_advance.onnx".into(),
                    size_mb: 6,
                },
                ModelFile {
                    filename: "tokens.txt".into(),
                    url: "https://huggingface.co/guest363/gigaam-v4-e2e-rnnt-int8-onnx/resolve/main/gigaam_vocab.txt".into(),
                    size_mb: 1,
                },
            ],
            downloaded: false,
            local_dir: String::new(),
        },
        ModelSpec {
            id: "gigaam-v3-e2e-ctc".into(),
            name: "GigaAM v3 E2E CTC (int8)".into(),
            family: "GigaAM v3".into(),
            decoder: "ctc".into(),
            languages: vec!["RU".into()],
            punctuation: true,
            streaming: false,
            vram_gb: 1.8,
            total_size_mb: 225,
            badge: "FAST · RU".into(),
            description: "Быстрый CTC-декодер со встроенной пунктуацией и нормализацией чисел. Минимальный расход VRAM, высокая скорость на GPU и CPU.".into(),
            files: vec![
                ModelFile {
                    filename: "model.int8.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_ctc.int8.onnx".into(),
                    size_mb: 224,
                },
                ModelFile {
                    filename: "tokens.txt".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_ctc_vocab.txt".into(),
                    size_mb: 1,
                },
            ],
            downloaded: false,
            local_dir: String::new(),
        },
        ModelSpec {
            id: "gigaam-v3-e2e-rnnt".into(),
            name: "GigaAM v3 E2E RNN-T (int8)".into(),
            family: "GigaAM v3".into(),
            decoder: "rnnt".into(),
            languages: vec!["RU".into()],
            punctuation: true,
            streaming: false,
            vram_gb: 2.2,
            total_size_mb: 245,
            badge: "BALANCED · RU".into(),
            description: "Проверенная русскоязычная модель со встроенной пунктуацией и нормализацией. Идеальна для лекций и интервью.".into(),
            files: vec![
                ModelFile {
                    filename: "encoder.int8.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_rnnt_encoder.int8.onnx".into(),
                    size_mb: 220,
                },
                ModelFile {
                    filename: "decoder.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_rnnt_decoder.int8.onnx".into(),
                    size_mb: 15,
                },
                ModelFile {
                    filename: "joiner.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_rnnt_joint.int8.onnx".into(),
                    size_mb: 10,
                },
                ModelFile {
                    filename: "tokens.txt".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_rnnt_vocab.txt".into(),
                    size_mb: 1,
                },
            ],
            downloaded: false,
            local_dir: String::new(),
        },
        ModelSpec {
            id: "gigaam-v3-e2e-ctc-fp32".into(),
            name: "GigaAM v3 E2E CTC (FP32 GPU)".into(),
            family: "GigaAM v3".into(),
            decoder: "ctc".into(),
            languages: vec!["RU".into()],
            punctuation: true,
            streaming: false,
            vram_gb: 3.0,
            total_size_mb: 890,
            badge: "GPU · FP32".into(),
            description: "Полноточная FP32-версия без квантования — оптимальна для видеокарт (RTX 4060 Ti) и сложного шумного аудио.".into(),
            files: vec![
                ModelFile {
                    filename: "model.int8.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_ctc.onnx".into(),
                    size_mb: 889,
                },
                ModelFile {
                    filename: "tokens.txt".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_e2e_ctc_vocab.txt".into(),
                    size_mb: 1,
                },
            ],
            downloaded: false,
            local_dir: String::new(),
        },
        ModelSpec {
            id: "gigaam-v3-rnnt".into(),
            name: "GigaAM v3 RNN-T (без пунктуации)".into(),
            family: "GigaAM v3".into(),
            decoder: "rnnt".into(),
            languages: vec!["RU".into()],
            punctuation: false,
            streaming: false,
            vram_gb: 2.0,
            total_size_mb: 240,
            badge: "RAW RNN-T".into(),
            description: "Классический RNN-T без пунктуации — точен на быстрой разговорной речи и диалогах.".into(),
            files: vec![
                ModelFile {
                    filename: "encoder.int8.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_rnnt_encoder.int8.onnx".into(),
                    size_mb: 220,
                },
                ModelFile {
                    filename: "decoder.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_rnnt_decoder.int8.onnx".into(),
                    size_mb: 12,
                },
                ModelFile {
                    filename: "joiner.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_rnnt_joint.int8.onnx".into(),
                    size_mb: 8,
                },
                ModelFile {
                    filename: "tokens.txt".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_vocab.txt".into(),
                    size_mb: 1,
                },
            ],
            downloaded: false,
            local_dir: String::new(),
        },
        ModelSpec {
            id: "gigaam-v3-ctc".into(),
            name: "GigaAM v3 CTC (int8)".into(),
            family: "GigaAM v3".into(),
            decoder: "ctc".into(),
            languages: vec!["RU".into()],
            punctuation: false,
            streaming: false,
            vram_gb: 1.5,
            total_size_mb: 224,
            badge: "ULTRA FAST".into(),
            description: "Самая быстрая базовая модель без пунктуации — подходит для черновых расшифровок и длинных записей.".into(),
            files: vec![
                ModelFile {
                    filename: "model.int8.onnx".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_ctc.int8.onnx".into(),
                    size_mb: 223,
                },
                ModelFile {
                    filename: "tokens.txt".into(),
                    url: "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/main/v3_vocab.txt".into(),
                    size_mb: 1,
                },
            ],
            downloaded: false,
            local_dir: String::new(),
        },
        ModelSpec {
            id: "silero-vad-v5".into(),
            name: "Silero VAD v5 (ONNX)".into(),
            family: "VAD".into(),
            decoder: "vad".into(),
            languages: vec!["ANY".into()],
            punctuation: false,
            streaming: true,
            vram_gb: 0.1,
            total_size_mb: 2,
            badge: "UTILITY".into(),
            description: "Детектор голосовой активности для умной сегментации длинных записей по паузам без обрыва фраз.".into(),
            files: vec![ModelFile {
                filename: "silero_vad.onnx".into(),
                url: "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx".into(),
                size_mb: 2,
            }],
            downloaded: false,
            local_dir: String::new(),
        },
    ];

    for m in &mut models {
        m.local_dir = model_dir(&m.id).to_string_lossy().to_string();
        m.downloaded = is_model_downloaded(m);
    }

    models
}

pub fn find_model(id: &str) -> Option<ModelSpec> {
    catalog().into_iter().find(|m| m.id == id)
}
