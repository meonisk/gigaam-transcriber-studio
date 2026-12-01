import { invoke, convertFileSrc } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { open, save } from "@tauri-apps/plugin-dialog";
import type {
  AudioDeviceInfo,
  BatchExportResult,
  DownloadProgressEvent,
  GpuInfo,
  LiveLevelEvent,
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
  deleteModel: (modelId: string) => invoke<void>("delete_model", { modelId }),
  getAudioDevices: () => invoke<AudioDeviceInfo[]>("get_audio_devices"),
  transcribeFile: (req: {
    jobId: string;
    filePath: string;
    modelId: string;
    device: string;
    targetSec?: number;
    maxSec?: number;
  }) => invoke<TranscribeResult>("transcribe_file", { req }),
  cancelTranscribe: () => invoke<void>("cancel_transcribe"),
  startLive: (deviceId: string, modelId: string, device: string) =>
    invoke<void>("start_live", { deviceId, modelId, device }),
  stopLive: () => invoke<void>("stop_live"),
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

  onDownloadProgress: (cb: (e: DownloadProgressEvent) => void): Promise<UnlistenFn> =>
    listen<DownloadProgressEvent>("model-download-progress", (ev) => cb(ev.payload)),

  onTranscribeProgress: (cb: (e: TranscribeProgressEvent) => void): Promise<UnlistenFn> =>
    listen<TranscribeProgressEvent>("transcribe-progress", (ev) => cb(ev.payload)),

  onTranscribeSegment: (cb: (e: TranscribeSegmentEvent) => void): Promise<UnlistenFn> =>
    listen<TranscribeSegmentEvent>("transcribe-segment", (ev) => cb(ev.payload)),

  onLiveLevel: (cb: (e: LiveLevelEvent) => void): Promise<UnlistenFn> =>
    listen<LiveLevelEvent>("live-level", (ev) => cb(ev.payload)),

  onLiveSegment: (cb: (e: TranscriptSegment) => void): Promise<UnlistenFn> =>
    listen<TranscriptSegment>("live-segment", (ev) => cb(ev.payload)),

  onLiveError: (cb: (msg: string) => void): Promise<UnlistenFn> =>
    listen<string>("live-error", (ev) => cb(ev.payload)),
};
