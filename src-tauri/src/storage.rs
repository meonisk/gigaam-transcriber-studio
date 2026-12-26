use anyhow::{Context, Result};
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::sync::LazyLock;
use tauri::utils::config::AppDirectoriesOverride;
use uuid::Uuid;

const MARKER: &str = "portable.flag";

fn detect(executable: &Path) -> Option<PathBuf> {
    let dir = executable.parent()?;
    // The extracted Linux runtime keeps the program in runtime/usr/bin.
    // Its libraries can be replaced without touching the sibling user data.
    if dir.ends_with("runtime/usr/bin") {
        let root = dir.ancestors().nth(3)?;
        return root.join(MARKER).is_file().then(|| root.to_owned());
    }
    dir.join(MARKER).is_file().then(|| dir.to_owned())
}

// The layout cannot change midway through a recording or a model download.
static PORTABLE: LazyLock<Option<PathBuf>> =
    LazyLock::new(|| std::env::current_exe().ok().and_then(|path| detect(&path)));

pub fn portable_dir() -> Option<&'static Path> {
    PORTABLE.as_deref()
}

pub fn data_root() -> PathBuf {
    if let Some(dir) = portable_dir() {
        return dir.to_owned();
    }
    dirs::data_local_dir()
        .or_else(dirs::home_dir)
        .unwrap_or_else(|| PathBuf::from("."))
        .join("GigaAM-Transcriber")
}

fn prepare(root: &Path) -> Result<()> {
    for subdir in ["models", "transcripts", "transcripts/.library", "profile"] {
        let path = root.join(subdir);
        fs::create_dir_all(&path).with_context(|| path.display().to_string())?;
        let probe = path.join(format!(".write-{}", Uuid::new_v4()));
        fs::File::create_new(&probe).with_context(|| path.display().to_string())?;
        fs::remove_file(probe)?;
    }
    Ok(())
}

pub fn configure(config: &mut tauri::Config) -> Result<()> {
    if let Some(dir) = portable_dir() {
        prepare(dir)?;
        // Both WebViews use this profile, including localStorage and the dictionary.
        let profile = dir.join("profile");
        config.app.app_directories_override = Some(AppDirectoriesOverride::Root(profile.clone()));
        // Do not hand a portable launch off to the installed program via single-instance.
        config.identifier.push_str(".portable");
        // Set these before Tauri starts WebKit or the audio threads.
        #[cfg(windows)]
        std::env::set_var("WEBVIEW2_USER_DATA_FOLDER", &profile);
        #[cfg(target_os = "linux")]
        std::env::set_var("XDG_CACHE_HOME", profile.join("cache"));
    }
    Ok(())
}

// Keep references within the portable folder relocatable. External files
// explicitly selected by the user remain at their original absolute paths.
pub fn pack_path(path: &str, root: &Path) -> String {
    if let Ok(local) = Path::new(path).strip_prefix(root) {
        if local
            .components()
            .all(|c| matches!(c, Component::Normal(_)))
        {
            return format!("./{}", local.to_string_lossy());
        }
    }
    path.to_owned()
}

pub fn unpack_path(path: &str, root: &Path) -> String {
    if let Some(rest) = path.strip_prefix("./") {
        let local = Path::new(rest);
        if local
            .components()
            .all(|c| matches!(c, Component::Normal(_)))
        {
            return root.join(local).to_string_lossy().into_owned();
        }
    }
    path.to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_sibling_marker_enables_portable_mode() {
        let dir = std::env::temp_dir().join(Uuid::new_v4().to_string());
        fs::create_dir(&dir).unwrap();
        let exe = dir.join("studio");
        assert_eq!(detect(&exe), None);
        fs::write(dir.join(MARKER), "").unwrap();
        assert_eq!(detect(&exe).as_deref(), Some(dir.as_path()));
        assert_eq!(
            detect(&dir.join("runtime/usr/bin/gigaam-transcriber")).as_deref(),
            Some(dir.as_path())
        );
        assert_eq!(
            detect(&dir.join("usr/lib/gigaam-transcriber/gigaam-transcriber")),
            None
        );
        prepare(&dir).unwrap();
        assert!(dir.join("transcripts/.library").is_dir());
        assert_eq!(fs::read_dir(dir.join("profile")).unwrap().count(), 0);
        fs::write(dir.join("models/test-file"), "keep").unwrap();
        prepare(&dir).unwrap();
        assert_eq!(
            fs::read_to_string(dir.join("models/test-file")).unwrap(),
            "keep"
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn references_move_with_the_folder_and_external_paths_stay_absolute() {
        let old = std::env::temp_dir().join("Studio");
        let new = std::env::temp_dir().join("Перенос программы");
        for local in [
            "transcripts/.library/test.wav",
            "transcripts",
            "recordings/a b.wav",
        ] {
            let packed = pack_path(&old.join(local).to_string_lossy(), &old);
            assert!(packed.starts_with("./"));
            assert_eq!(Path::new(&unpack_path(&packed, &new)), new.join(local));
        }
        let external = old.with_file_name("Studio Extra").join("input.wav");
        assert_eq!(
            Path::new(&pack_path(&external.to_string_lossy(), &old)),
            external
        );
        assert_eq!(unpack_path("./../escape", &new), "./../escape");
    }
}
