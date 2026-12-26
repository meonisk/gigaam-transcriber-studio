import { invoke, convertFileSrc } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { open, save } from "@tauri-apps/plugin-dialog";
import type {
  AudioDeviceInfo,
  BatchExportResult,
  DownloadProgressEvent,
  GpuInfo,
  Finished,
  LiveRequest,
  LiveUpdate,
  Recognition,
  ModelSpec,
  SavedTranscript,
  StorageInfo,
  TranscribeProgressEvent,
  TranscribeResult,
  TranscribeSegmentEvent,
  TranscriptSegment,
} from "../types";

export const api = {
  getGpuInfo: () => invoke<GpuInfo>("get_gpu_info"),
  getModels: () => invoke<ModelSpec[]>("get_models"),
  getStorageInfo: () => invoke<StorageInfo>("get_storage_info"),
  getDefaultOutputDir: () => invoke<string>("get_default_output_dir"),
  unloadModel: () => invoke<void>("unload_model"),
  openModelsDir: () => invoke<void>("open_models_dir"),
  openFolder: (path: string) => invoke<void>("open_folder", { path }),
  downloadModel: (modelId: string) => invoke<string>("download_model", { modelId }),
  cancelDownload: (modelId: string) => invoke<void>("cancel_download", { modelId }),
  deleteModel: (modelId: string) => invoke<void>("delete_model", { modelId }),
  getAudioDevices: () => invoke<AudioDeviceInfo[]>("get_audio_devices"),
  transcribeFile: (req: {
    jobId: string;
    filePath: string;
    modelId: string;
    device: string;
    recognition: Recognition;
    targetSec?: number;
    maxSec?: number;
  }) => invoke<TranscribeResult>("transcribe_file", { req }),
  cancelTranscribe: () => invoke<void>("cancel_transcribe"),
  startLive: (id: string, req: LiveRequest) => invoke<void>("start_live", { id, req }),
  controlLive: (id: string, action: string) => invoke<void>("control_live", { id, action }),
  desktopInit: () => invoke<[string | null, boolean, boolean, boolean]>("desktop_init"),
  showMain: () => invoke<void>("show_main"),
  discardRecording: (id: string) => invoke<void>("discard_recording", { id }),
  setShortcut: (shortcut: string, background: boolean) => invoke<void>("set_shortcut", { shortcut, background }),
  setAutostart: (enabled: boolean) => invoke<void>("set_autostart", { enabled }),
  recordingStatus: (active: boolean, dictation: boolean, overlay: string) =>
    invoke<void>("recording_status", { active, dictation, overlay }),
  deliver: (text: string, paste = false, restore = false) => invoke<void>("deliver_text", { text, paste, restore }),
  format: (text: string, port: number, model: string, prompt: string) =>
    invoke<string>("format_dictation", { text, port, model, prompt }),
  saveExport: (segments: TranscriptSegment[], format: string, outputPath: string) =>
    invoke<void>("save_export", { segments, format, outputPath }),
  exportMulti: (
    baseName: string,
    segments: TranscriptSegment[],
    formats: string[],
    outputDir?: string | null
  ) =>
    invoke<BatchExportResult>("export_multi", {
      baseName,
      segments,
      formats,
      outputDir: outputDir ?? null,
    }),
  listLibrary: () => invoke<SavedTranscript[]>("list_library"),
  saveLibraryTranscript: (item: SavedTranscript) =>
    invoke<SavedTranscript>("save_library_transcript", { item }),
  deleteLibraryTranscript: (id: string) =>
    invoke<void>("delete_library_transcript", { id }),

  pickAudioFiles: async (): Promise<string[]> => {
    const selected = await open({
      multiple: true,
      filters: [
        {
          name: "Аудио / Видео",
          extensions: ["wav", "mp3", "flac", "ogg", "m4a", "aac", "mp4", "mkv", "webm"],
        },
      ],
    });
    if (!selected) return [];
    return Array.isArray(selected) ? selected : [selected];
  },

  pickFolder: async (): Promise<string | null> => {
    const selected = await open({
      directory: true,
      multiple: false,
    });
    if (!selected || Array.isArray(selected)) return null;
    return selected;
  },

  pickExportPath: async (defaultName: string, format: string): Promise<string | null> => {
    return await save({
      defaultPath: `${defaultName}.${format}`,
      filters: [{ name: format.toUpperCase(), extensions: [format] }],
    });
  },

  fileUrl: (path: string) => convertFileSrc(path),
  editorAudio: (id: string) => invoke<ArrayBuffer>("editor_audio", { id }),

  onDownloadProgress: (cb: (e: DownloadProgressEvent) => void): Promise<UnlistenFn> =>
    listen<DownloadProgressEvent>("model-download-progress", (ev) => cb(ev.payload)),

  onTranscribeProgress: (cb: (e: TranscribeProgressEvent) => void): Promise<UnlistenFn> =>
    listen<TranscribeProgressEvent>("transcribe-progress", (ev) => cb(ev.payload)),

  onTranscribeSegment: (cb: (e: TranscribeSegmentEvent) => void): Promise<UnlistenFn> =>
    listen<TranscribeSegmentEvent>("transcribe-segment", (ev) => cb(ev.payload)),

  onUpdate: (cb: (ev: [string, LiveUpdate]) => void) =>
    listen<[string, LiveUpdate]>("live-update", (ev) => cb(ev.payload)),
  onFinished: (cb: (ev: Finished) => void) => listen<Finished>("live-finished", (ev) => cb(ev.payload)),
  onAction: (cb: (action: string) => void) => listen<string>("dictation-action", (ev) => cb(ev.payload)),
};
