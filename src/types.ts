export interface GpuInfo {
  available: boolean;
  name: string;
  vramUsedMb: number;
  vramTotalMb: number;
  utilizationPct: number;
  temperatureC: number;
  driverVersion: string;
  providers: string[];
}

export interface StorageInfo {
  modelsDir: string;
  portable: boolean;
  totalSizeMb: number;
  loadedModelId: string | null;
  loadedProvider: string | null;
}

export interface ModelFile {
  filename: string;
  url: string;
  sizeMb: number;
}

export interface ModelSpec {
  id: string;
  name: string;
  family: string;
  decoder: string;
  languages: string[];
  punctuation: boolean;
  streaming: boolean;
  vramGb: number;
  totalSizeMb: number;
  badge: string;
  description: string;
  files: ModelFile[];
  downloaded: boolean;
  localDir: string;
}

export interface DownloadProgressEvent {
  modelId: string;
  filename: string;
  downloadedBytes: number;
  totalBytes: number;
  percent: number;
  done: boolean;
}

export interface AudioDeviceInfo {
  id: string;
  name: string;
  kind: "input" | "loopback";
}

export interface TranscriptSegment {
  id: string;
  start: number;
  end: number;
  text: string;
  speaker?: string | null;
}

export interface SavedTranscript {
  id: string;
  title: string;
  audioPath: string | null;
  modelId: string;
  durationSec: number;
  createdAt: string;
  updatedAt: string;
  exportedFormats: string[];
  exportedDir: string | null;
  segments: TranscriptSegment[];
}

export interface BatchExportResult {
  outputDir: string;
  files: string[];
}

export interface TranscribeProgressEvent {
  jobId: string;
  stage: string;
  percent: number;
  currentChunk: number;
  totalChunks: number;
  provider: string;
  rtf: number;
  etaSec: number | null;
}

export interface TranscribeSegmentEvent {
  jobId: string;
  segment: TranscriptSegment;
}

export interface TranscribeResult {
  jobId: string;
  filePath: string;
  durationSec: number;
  elapsedSec: number;
  rtf: number;
  provider: string;
  cancelled: boolean;
  segments: TranscriptSegment[];
}

export interface TranscribeJob {
  id: string;
  libraryId?: string;
  filePath: string;
  fileName: string;
  modelId: string;
  device: string;
  status: "queued" | "running" | "done" | "cancelled" | "error";
  stage: string;
  percent: number;
  provider?: string;
  durationSec?: number;
  elapsedSec?: number;
  rtf?: number;
  etaSec?: number | null;
  error?: string;
  savedFormats: string[];
  savedDir?: string | null;
  segments: TranscriptSegment[];
}

export interface LiveLevelEvent {
  rms: number;
  speaking: boolean;
  elapsedSec: number;
}

export interface ToastItem {
  id: string;
  text: string;
  kind: "info" | "success" | "error";
}

export type ActiveTab = "transcribe" | "library" | "live" | "editor" | "models";
