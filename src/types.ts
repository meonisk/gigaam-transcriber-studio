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
  dataDir: string;
  modelsDir: string;
  portable: boolean;
  totalSizeMb: number;
  loadedModelId: string | null;
  loadedProvider: string | null;
}

export interface ModelFile {
  filename: string;
  url: string;
  bytes: number;
  sha256: string;
}

export interface ModelSpec {
  id: string;
  name: string;
  family: string;
  decoder: string;
  languages: string[];
  punctuation: boolean;
  totalSizeMb: number;
  badge: string;
  description: string;
  files: ModelFile[];
  downloaded: boolean;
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

export interface Recognition {
  language: string;
  translate: boolean;
}

export interface LiveRequest {
  modelId: string;
  device: string;
  deviceId: string;
  recognition: Recognition;
  silenceMs: number;
  threshold: number;
  drafts: boolean;
  saveAudio: boolean;
  dictation: boolean;
}

export type LiveUpdate =
  | { type: "ready"; silero: boolean }
  | { type: "provider"; name: string }
  | { type: "level"; rms: number; speaking: boolean; elapsed: number }
  | { type: "text"; segment: TranscriptSegment; draft: boolean };

export interface LiveResult {
  durationSec: number;
  segments: TranscriptSegment[];
  audioPath: string | null;
  error: string | null;
}

export type Finished = [string, boolean, { Ok: LiveResult } | { Err: string }];

export interface ToastItem {
  id: string;
  text: string;
  kind: "info" | "success" | "error";
}

export type ActiveTab = "transcribe" | "library" | "live" | "dictation" | "editor" | "models";
