use crate::asr::catalog::{find_model, model_dir};
use crate::asr::mel::compute_log_mel;
use anyhow::{anyhow, Context, Result};
use ndarray::{Array1, Array2, Array3, ArrayD};
use ort::environment::Environment;
use ort::ep::{self, ExecutionProviderDispatch};
use ort::session::builder::GraphOptimizationLevel;
use ort::session::Session;
use ort::value::Tensor;
use std::path::Path;
use std::sync::OnceLock;

static ORT_ENV: OnceLock<Environment> = OnceLock::new();

pub(crate) fn get_ort_env() -> Result<&'static Environment> {
    if let Some(env) = ORT_ENV.get() {
        return Ok(env);
    }
    let env = ort::init()
        .build()
        .map_err(|e| anyhow!("ORT environment error: {}", e))?;
    let _ = ORT_ENV.set(env);
    ORT_ENV
        .get()
        .ok_or_else(|| anyhow!("ORT environment unavailable"))
}

pub struct GigaAmEngine {
    pub model_id: String,
    pub decoder_type: String,
    pub active_provider: String,
    tokens: Vec<String>,
    blank_id: usize,
    encoder: Session,
    decoder: Option<Session>,
    joiner: Option<Session>,
}

impl GigaAmEngine {
    pub fn load(model_id: &str, device_pref: &str) -> Result<Self> {
        let spec = find_model(model_id).ok_or_else(|| anyhow!("Unknown model: {}", model_id))?;
        let dir = model_dir(&spec.id);
        if !dir.exists() {
            return Err(anyhow!(
                "Модель '{}' не скачана. Скачайте её во вкладке «Модели и GPU».",
                spec.name
            ));
        }

        let tokens_path = dir.join("tokens.txt");
        let tokens = load_tokens(&tokens_path)?;
        let blank_id = tokens
            .iter()
            .position(|t| t == "<blk>" || t == "<blank>" || t == "▁<blk>")
            .unwrap_or(tokens.len());

        let (encoder_path, mode) = match spec.decoder.as_str() {
            "rnnt_advance" => (dir.join("encoder.int8.onnx"), "rnnt_advance"),
            "rnnt" => (dir.join("encoder.int8.onnx"), "rnnt"),
            _ => {
                let ctc_path = dir.join("model.int8.onnx");
                if ctc_path.exists() {
                    (ctc_path, "ctc")
                } else {
                    (dir.join("encoder.int8.onnx"), "ctc")
                }
            }
        };

        let (encoder, active_provider) = build_session(&encoder_path, device_pref)?;

        let (decoder, joiner) = match mode {
            "rnnt" => {
                let (dec, _) = build_session(&dir.join("decoder.onnx"), device_pref)?;
                let (joi, _) = build_session(&dir.join("joiner.onnx"), device_pref)?;
                (Some(dec), Some(joi))
            }
            "rnnt_advance" => {
                let (adv, _) = build_session(&dir.join("advance.onnx"), device_pref)?;
                (Some(adv), None)
            }
            _ => (None, None),
        };

        Ok(Self {
            model_id: spec.id,
            decoder_type: spec.decoder,
            active_provider,
            tokens,
            blank_id,
            encoder,
            decoder,
            joiner,
        })
    }

    pub fn transcribe_chunk(&mut self, samples_16k: &[f32]) -> Result<String> {
        if samples_16k.len() < 320 {
            return Ok(String::new());
        }

        let mel = compute_log_mel(samples_16k); // [64, T]
        let (n_mels, n_frames) = mel.dim();

        // Shape [1, 64, T]
        let mut features = Array3::<f32>::zeros((1, n_mels, n_frames));
        for m in 0..n_mels {
            for t in 0..n_frames {
                features[[0, m, t]] = mel[[m, t]];
            }
        }
        let lengths = Array1::<i64>::from_vec(vec![n_frames as i64]);

        match self.decoder_type.as_str() {
            "ctc" => self.run_ctc(features, lengths),
            "rnnt_advance" => self.run_rnnt_advance(features, lengths),
            _ => self.run_rnnt(features, lengths),
        }
    }

    fn run_ctc(&mut self, features: Array3<f32>, lengths: Array1<i64>) -> Result<String> {
        let feat_tensor = Tensor::from_array(features)?;
        let len_tensor = Tensor::from_array(lengths)?;

        let outputs = self.encoder.run(ort::inputs![feat_tensor, len_tensor])?;
        let logits: ArrayD<f32> = outputs[0].try_extract_array::<f32>()?.into_owned();
        let shape = logits.shape();
        if shape.len() != 3 {
            return Err(anyhow!("Unexpected CTC logits shape: {:?}", shape));
        }

        let time_steps = shape[1];
        let vocab_size = shape[2];
        let mut prev_id = self.blank_id;
        let mut token_ids = Vec::new();

        for t in 0..time_steps {
            let mut best_id = 0usize;
            let mut best_val = f32::NEG_INFINITY;
            for v in 0..vocab_size {
                let val = logits[[0, t, v]];
                if val > best_val {
                    best_val = val;
                    best_id = v;
                }
            }
            if best_id != self.blank_id && best_id != prev_id {
                token_ids.push(best_id);
            }
            prev_id = best_id;
        }

        Ok(decode_tokens(&token_ids, &self.tokens))
    }

    fn run_rnnt_advance(&mut self, features: Array3<f32>, lengths: Array1<i64>) -> Result<String> {
        let feat_tensor = Tensor::from_array(features)?;
        let len_tensor = Tensor::from_array(lengths)?;

        let enc_outputs = self.encoder.run(ort::inputs![feat_tensor, len_tensor])?;
        // GigaAM v4 encoder outputs: [0] = encoded_len (i64 [B]), [1] = head_outputs (f32 [1, B, T, 320])
        let encoded_len: ArrayD<i64> = enc_outputs[0].try_extract_array::<i64>()?.into_owned();
        let head_outputs: ArrayD<f32> = enc_outputs[1].try_extract_array::<f32>()?.into_owned();

        let advance = self
            .decoder
            .as_mut()
            .ok_or_else(|| anyhow!("Advance decoder session not loaded"))?;

        // GigaAM v4 advance.onnx runs the full greedy RNN-T loop in a single ONNX call:
        // inputs: projected (f32 [1, B, T, 320]), lengths (i64 [B])
        // output: tokens (i64 [steps, ..., B])
        let adv_outputs = advance.run(ort::inputs![
            Tensor::from_array(head_outputs)?,
            Tensor::from_array(encoded_len)?
        ])?;
        let tokens_arr: ArrayD<i64> = adv_outputs[0].try_extract_array::<i64>()?.into_owned();

        let token_ids: Vec<usize> = tokens_arr
            .iter()
            .filter_map(|&id| {
                if id >= 0 && (id as usize) != self.blank_id {
                    Some(id as usize)
                } else {
                    None
                }
            })
            .collect();

        Ok(decode_tokens(&token_ids, &self.tokens))
    }

    fn run_rnnt(&mut self, features: Array3<f32>, lengths: Array1<i64>) -> Result<String> {
        let feat_tensor = Tensor::from_array(features)?;
        let len_tensor = Tensor::from_array(lengths)?;

        let enc_outputs = self.encoder.run(ort::inputs![feat_tensor, len_tensor])?;
        let enc_out: ArrayD<f32> = enc_outputs[0].try_extract_array::<f32>()?.into_owned();
        let shape = enc_out.shape();
        if shape.len() != 3 {
            return Err(anyhow!("Unexpected RNN-T encoder shape: {:?}", shape));
        }

        // Handle either [1, D, T] or [1, T, D]
        let (time_steps, enc_dim, transposed) = if shape[1] == 768 {
            (shape[2], shape[1], true)
        } else {
            (shape[1], shape[2], false)
        };

        let decoder = self
            .decoder
            .as_mut()
            .ok_or_else(|| anyhow!("Decoder session not loaded"))?;
        let joiner = self
            .joiner
            .as_mut()
            .ok_or_else(|| anyhow!("Joiner session not loaded"))?;

        let mut token_ids: Vec<usize> = Vec::new();
        let mut pred_token: i64 = self.blank_id as i64;
        let mut state_h = Array3::<f32>::zeros((1, 1, 320));
        let mut state_c = Array3::<f32>::zeros((1, 1, 320));

        // Initial decoder step
        let mut dec_vec: Vec<f32> = {
            let x = Array2::<i64>::from_elem((1, 1), pred_token);
            let outs = decoder.run(ort::inputs![
                Tensor::from_array(x)?,
                Tensor::from_array(state_h.clone())?,
                Tensor::from_array(state_c.clone())?
            ])?;
            let d_out: ArrayD<f32> = outs[0].try_extract_array::<f32>()?.into_owned();
            if outs.len() >= 3 {
                if let Ok(h) = outs[1].try_extract_array::<f32>() {
                    if h.len() == state_h.len() {
                        let dim = state_h.raw_dim();
                        state_h.assign(&h.into_shape_with_order(dim)?);
                    }
                }
                if let Ok(c) = outs[2].try_extract_array::<f32>() {
                    if c.len() == state_c.len() {
                        let dim = state_c.raw_dim();
                        state_c.assign(&c.into_shape_with_order(dim)?);
                    }
                }
            }
            d_out.iter().copied().collect()
        };

        let dec_dim = dec_vec.len();
        let max_sym_per_step = 4usize;

        for t in 0..time_steps {
            let mut enc_frame = Array3::<f32>::zeros((1, enc_dim, 1));
            for d in 0..enc_dim {
                enc_frame[[0, d, 0]] = if transposed {
                    enc_out[[0, d, t]]
                } else {
                    enc_out[[0, t, d]]
                };
            }

            for _ in 0..max_sym_per_step {
                let mut dec_frame = Array3::<f32>::zeros((1, dec_dim, 1));
                for d in 0..dec_dim {
                    dec_frame[[0, d, 0]] = dec_vec[d];
                }

                let j_outs = joiner.run(ort::inputs![
                    Tensor::from_array(enc_frame.clone())?,
                    Tensor::from_array(dec_frame)?
                ])?;
                let logits: ArrayD<f32> = j_outs[0].try_extract_array::<f32>()?.into_owned();

                let mut best_id = 0usize;
                let mut best_val = f32::NEG_INFINITY;
                for (idx, &val) in logits.iter().enumerate() {
                    if val > best_val {
                        best_val = val;
                        best_id = idx;
                    }
                }

                if best_id == self.blank_id {
                    break;
                }

                token_ids.push(best_id);
                pred_token = best_id as i64;

                let x = Array2::<i64>::from_elem((1, 1), pred_token);
                let outs = decoder.run(ort::inputs![
                    Tensor::from_array(x)?,
                    Tensor::from_array(state_h.clone())?,
                    Tensor::from_array(state_c.clone())?
                ])?;
                let d_out: ArrayD<f32> = outs[0].try_extract_array::<f32>()?.into_owned();
                if outs.len() >= 3 {
                    if let Ok(h) = outs[1].try_extract_array::<f32>() {
                        if h.len() == state_h.len() {
                            let dim = state_h.raw_dim();
                            state_h.assign(&h.into_shape_with_order(dim)?);
                        }
                    }
                    if let Ok(c) = outs[2].try_extract_array::<f32>() {
                        if c.len() == state_c.len() {
                            let dim = state_c.raw_dim();
                            state_c.assign(&c.into_shape_with_order(dim)?);
                        }
                    }
                }
                dec_vec = d_out.iter().copied().collect();
            }
        }

        Ok(decode_tokens(&token_ids, &self.tokens))
    }
}

fn build_session(path: &Path, device_pref: &str) -> Result<(Session, String)> {
    let env = get_ort_env()?;
    let pref = device_pref.to_lowercase();

    let mut try_providers: Vec<(&str, Vec<ExecutionProviderDispatch>)> = Vec::new();
    #[cfg(windows)]
    if pref == "directml" || pref == "auto" {
        try_providers.push((
            "DirectML (GPU)",
            vec![ep::DirectML::default().build().error_on_failure()],
        ));
    }
    #[cfg(any(windows, target_os = "linux"))]
    if pref == "cuda" || pref == "auto" {
        try_providers.push((
            "CUDA (GPU)",
            vec![ep::CUDA::default().build().error_on_failure()],
        ));
    }
    try_providers.push(("CPU", vec![ep::CPU::default().build()]));

    let mut last_err = None;
    for (label, eps) in try_providers {
        let res = (|| -> anyhow::Result<Session> {
            let mut builder = Session::builder(env).map_err(|e| anyhow!("{}", e))?;
            builder = builder
                .with_optimization_level(GraphOptimizationLevel::Level3)
                .map_err(|e| anyhow!("{}", e))?;
            if label.starts_with("DirectML") {
                builder = builder
                    .with_memory_pattern(false)
                    .map_err(|e| anyhow!("{}", e))?;
            }
            builder = builder
                .with_execution_providers(eps)
                .map_err(|e| anyhow!("{}", e))?;
            let session = builder
                .commit_from_file(path)
                .map_err(|e| anyhow!("{}", e))?;
            Ok(session)
        })();

        match res {
            Ok(session) => return Ok((session, label.to_string())),
            Err(e) => {
                last_err = Some(e);
            }
        }
    }

    Err(anyhow!(
        "Failed to load ONNX model {:?}: {:?}",
        path,
        last_err
    ))
}

fn load_tokens(path: &Path) -> Result<Vec<String>> {
    let content = std::fs::read_to_string(path)
        .with_context(|| format!("Cannot read tokens file {:?}", path))?;
    let mut pairs: Vec<(usize, String)> = Vec::new();
    for (line_idx, line) in content.lines().enumerate() {
        if line.is_empty() {
            continue;
        }
        let mut parts = line.rsplitn(2, ' ');
        if let (Some(id_str), Some(tok)) = (parts.next(), parts.next()) {
            if let Ok(id) = id_str.trim().parse::<usize>() {
                pairs.push((id, tok.to_string()));
                continue;
            }
        }
        pairs.push((line_idx, line.to_string()));
    }
    let max_id = pairs.iter().map(|(id, _)| *id).max().unwrap_or(0);
    let mut vocab = vec![String::new(); max_id + 1];
    for (id, tok) in pairs {
        vocab[id] = tok;
    }
    Ok(vocab)
}

fn decode_tokens(ids: &[usize], vocab: &[String]) -> String {
    let mut out = String::new();
    for &id in ids {
        if let Some(tok) = vocab.get(id) {
            if tok == "<blk>" || tok == "<blank>" || tok == "<unk>" {
                continue;
            }
            out.push_str(tok);
        }
    }
    out.replace('▁', " ").trim().to_string()
}
