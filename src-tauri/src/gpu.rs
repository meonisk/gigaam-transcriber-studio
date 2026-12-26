use serde::{Deserialize, Serialize};
use std::process::Command;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GpuInfo {
    pub available: bool,
    pub name: String,
    pub vram_used_mb: u64,
    pub vram_total_mb: u64,
    pub utilization_pct: u32,
    pub temperature_c: u32,
    pub driver_version: String,
    pub providers: Vec<String>,
}

impl Default for GpuInfo {
    fn default() -> Self {
        Self {
            available: false,
            name: "No NVIDIA GPU detected".to_string(),
            vram_used_mb: 0,
            vram_total_mb: 0,
            utilization_pct: 0,
            temperature_c: 0,
            driver_version: String::new(),
            providers: available_providers(),
        }
    }
}

pub fn available_providers() -> Vec<String> {
    let mut providers = vec!["auto".to_string()];
    #[cfg(target_os = "windows")]
    providers.push("directml".to_string());
    #[cfg(target_os = "linux")]
    providers.push("vulkan".to_string());
    #[cfg(any(target_os = "linux", windows))]
    providers.push("cuda".to_string());
    providers.push("cpu".to_string());
    providers
}

pub fn query_gpu_info() -> GpuInfo {
    let mut cmd = Command::new("nvidia-smi");
    cmd.args([
        "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,driver_version",
        "--format=csv,noheader,nounits",
    ]);

    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let output = match cmd.output() {
        Ok(o) if o.status.success() => o,
        _ => return GpuInfo::default(),
    };

    let stdout = String::from_utf8_lossy(&output.stdout);
    let line = match stdout.lines().next() {
        Some(l) if !l.trim().is_empty() => l,
        _ => return GpuInfo::default(),
    };

    let parts: Vec<&str> = line.split(',').map(|s| s.trim()).collect();
    if parts.len() < 6 {
        return GpuInfo::default();
    }

    GpuInfo {
        available: true,
        name: parts[0].to_string(),
        vram_used_mb: parts[1].parse().unwrap_or(0),
        vram_total_mb: parts[2].parse().unwrap_or(0),
        utilization_pct: parts[3].parse().unwrap_or(0),
        temperature_c: parts[4].parse().unwrap_or(0),
        driver_version: parts[5].to_string(),
        providers: available_providers(),
    }
}
