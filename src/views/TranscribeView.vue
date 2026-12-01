<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import {
  Upload,
  Play,
  Square,
  FileAudio,
  Save,
  Edit3,
  Trash2,
  Cpu,
  Sparkles,
  AlertTriangle,
  Copy,
  Clock,
  FolderOpen,
  CheckCircle2,
} from "lucide-vue-next";
import { useAppStore, ALL_FORMATS } from "../stores/app";
import { api } from "../lib/tauri";

const store = useAppStore();
const dragging = ref(false);
let unlistenDrag: (() => void) | null = null;

onMounted(async () => {
  try {
    unlistenDrag = await getCurrentWebview().onDragDropEvent((event) => {
      if (event.payload.type === "over") {
        dragging.value = true;
      } else if (event.payload.type === "drop") {
        dragging.value = false;
        if (event.payload.paths.length > 0) {
          store.addFiles(event.payload.paths);
        }
      } else {
        dragging.value = false;
      }
    });
  } catch {
    // ignore outside tauri
  }
});

onUnmounted(() => {
  if (unlistenDrag) unlistenDrag();
});

const hasQueued = computed(() => store.jobs.some((j) => j.status === "queued"));
const isRunning = computed(() => store.jobs.some((j) => j.status === "running"));
const modelReady = computed(() => Boolean(store.activeModel?.downloaded));
const doneJobsCount = computed(
  () => store.jobs.filter((j) => (j.status === "done" || j.status === "cancelled") && j.segments.length > 0).length
);

async function pickFiles() {
  const paths = await api.pickAudioFiles();
  if (paths.length > 0) {
    store.addFiles(paths);
  }
}

function removeJob(id: string) {
  store.jobs = store.jobs.filter((j) => j.id !== id);
}

function fmtSec(sec?: number | null) {
  if (sec === undefined || sec === null || !Number.isFinite(sec)) return "—";
  const total = Math.max(0, Math.round(sec));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function speedLabel(rtf?: number) {
  if (!rtf || rtf <= 0) return null;
  return `${(1 / rtf).toFixed(1)}x RT`;
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <h1>Транскрипция файлов</h1>
        <p class="subtitle">
          Пакетная обработка на GPU · потоковое декодирование · автосохранение в выбранные форматы
        </p>
      </div>
      <div class="head-controls">
        <select v-model="store.selectedModelId" class="select" :disabled="isRunning">
          <option v-for="m in store.asrModels" :key="m.id" :value="m.id">
            {{ m.name }} {{ m.downloaded ? "✓" : "(не скачана)" }}
          </option>
        </select>
        <select v-model="store.selectedDevice" class="select" :disabled="isRunning">
          <option value="auto">Auto (GPU → CPU)</option>
          <option value="directml">DirectML (GPU)</option>
          <option value="cuda">CUDA (NVIDIA)</option>
          <option value="cpu">CPU</option>
        </select>
        <button
          v-if="!isRunning"
          class="btn btn-primary"
          :disabled="!hasQueued"
          @click="store.runQueue()"
        >
          <Play :size="15" />
          Запустить ({{ store.jobs.filter((j) => j.status === "queued").length }})
        </button>
        <button
          v-else
          class="btn btn-danger"
          @click="store.cancelActiveJob()"
        >
          <Square :size="14" />
          Остановить
        </button>
      </div>
    </header>

    <!-- Batch export & auto-save toolbar -->
    <section class="card export-bar">
      <div class="bar-group">
        <label class="toggle">
          <input
            type="checkbox"
            :checked="store.autoSave"
            @change="store.setAutoSave(($event.target as HTMLInputElement).checked)"
          />
          <span>Автосохранение</span>
        </label>
        <div class="chips">
          <button
            v-for="fmt in ALL_FORMATS"
            :key="fmt"
            type="button"
            class="chip"
            :class="{ active: store.exportFormats.includes(fmt) }"
            @click="store.toggleFormat(fmt)"
          >
            {{ fmt.toUpperCase() }}
          </button>
        </div>
      </div>

      <div class="bar-group bar-right">
        <button
          class="btn btn-sm btn-ghost dir-btn"
          :title="store.outputDir"
          @click="store.chooseOutputDir()"
        >
          <FolderOpen :size="14" />
          <span class="dir-text">{{ store.outputDir || "Папка сохранения..." }}</span>
        </button>
        <button
          class="btn btn-sm"
          title="Открыть папку с результатами"
          @click="store.openOutputDir()"
        >
          Открыть папку
        </button>
        <button
          v-if="doneJobsCount > 0"
          class="btn btn-sm btn-success"
          @click="store.saveAllCompletedJobs()"
        >
          <Save :size="14" />
          Сохранить все ({{ doneJobsCount }})
        </button>
      </div>
    </section>

    <div v-if="!modelReady" class="card warn-banner">
      <div class="warn-left">
        <AlertTriangle :size="18" />
        <span>
          Выбранная модель ещё не скачана. Скачайте её один раз, чтобы запустить транскрипцию.
        </span>
      </div>
      <button class="btn btn-primary btn-sm" @click="store.activeTab = 'models'">
        Перейти в «Модели и GPU»
      </button>
    </div>

    <div class="dropzone card" :class="{ dragging }" @click="pickFiles">
      <div class="drop-icon">
        <Upload :size="26" />
      </div>
      <div class="drop-title">Перетащите файлы сюда или нажмите для выбора</div>
      <div class="drop-hint">
        WAV, MP3, FLAC, OGG, M4A, AAC, MP4 · Можно закинуть сразу пачку файлов
      </div>
      <button class="btn btn-sm" type="button" @click.stop="pickFiles">
        Выбрать файлы
      </button>
    </div>

    <div v-if="store.jobs.length === 0" class="empty card">
      <Sparkles :size="19" />
      <span>Очередь пуста. Добавьте один или несколько файлов выше.</span>
    </div>

    <div v-else class="job-list">
      <div v-for="job in store.jobs" :key="job.id" class="job card">
        <div class="job-top">
          <div class="job-info">
            <FileAudio :size="20" class="job-icon" />
            <div>
              <div class="job-title-row">
                <span class="job-name">{{ job.fileName }}</span>
                <span
                  v-if="job.savedFormats.length > 0"
                  class="save-pill saved"
                >
                  <CheckCircle2 :size="12" />
                  Сохранено ({{ job.savedFormats.map((f) => f.toUpperCase()).join(", ") }})
                </span>
                <span
                  v-else-if="job.segments.length > 0 && job.status !== 'running'"
                  class="save-pill unsaved"
                >
                  <span class="save-dot" />
                  Не сохранено
                </span>
              </div>
              <div class="job-meta">
                <span>{{ job.stage }}</span>
                <span v-if="job.provider" class="badge badge-accent">
                  <Cpu :size="11" /> {{ job.provider }}
                </span>
                <span v-if="job.status === 'running' && job.etaSec" class="badge">
                  <Clock :size="11" /> ~{{ fmtSec(job.etaSec) }}
                </span>
                <span v-if="job.durationSec" class="badge">
                  {{ fmtSec(job.durationSec) }}
                </span>
                <span v-if="speedLabel(job.rtf)" class="badge badge-green">
                  {{ speedLabel(job.rtf) }}
                </span>
              </div>
            </div>
          </div>

          <div class="job-actions">
            <template v-if="job.segments.length > 0 && job.status !== 'running'">
              <button
                class="btn btn-sm btn-primary"
                @click="
                  store.openInEditor(job.fileName, job.segments, job.filePath, {
                    id: job.libraryId,
                    modelId: job.modelId,
                    durationSec: job.durationSec,
                    savedFormats: job.savedFormats,
                    savedDir: job.savedDir,
                  })
                "
              >
                <Edit3 :size="14" /> Редактор
              </button>
              <button
                class="btn btn-sm"
                :class="job.savedFormats.length === 0 ? 'btn-success' : ''"
                title="Сохранить в выбранные форматы в папку экспорта"
                @click="store.saveJobOutputs(job).then(() => store.notify(`Сохранено: ${job.fileName}`, 'success'))"
              >
                <Save :size="14" /> {{ job.savedFormats.length > 0 ? "Пересохранить" : "Сохранить" }}
              </button>
              <button
                class="btn btn-sm"
                title="Скопировать текст"
                @click="store.copyTranscript(job.segments)"
              >
                <Copy :size="14" />
              </button>
              <button
                v-if="job.savedDir"
                class="btn btn-sm"
                title="Открыть папку с файлами"
                @click="store.openOutputDir(job.savedDir)"
              >
                <FolderOpen :size="14" />
              </button>
            </template>
            <button
              v-if="job.status !== 'running'"
              class="btn btn-sm btn-ghost"
              title="Удалить из очереди"
              @click="removeJob(job.id)"
            >
              <Trash2 :size="14" />
            </button>
          </div>
        </div>

        <div v-if="job.status === 'running' || job.percent > 0" class="job-prog">
          <div class="progress-bar">
            <div class="progress-fill" :style="{ width: `${job.percent}%` }" />
          </div>
          <span class="pct">{{ Math.round(job.percent) }}%</span>
        </div>

        <div v-if="job.segments.length > 0" class="live-preview">
          <div
            v-for="seg in job.segments.slice(-3)"
            :key="seg.id"
            class="preview-line"
          >
            <span class="preview-ts">{{ fmtSec(seg.start) }}</span>
            <span class="preview-txt">{{ seg.text }}</span>
          </div>
          <div v-if="job.segments.length > 3" class="preview-more">
            Всего сегментов: {{ job.segments.length }}
          </div>
        </div>

        <div v-if="job.error" class="job-error">{{ job.error }}</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  flex-wrap: wrap;
}
h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.02em;
}
.subtitle {
  margin: 4px 0 0;
  color: var(--text-1);
  font-size: 13px;
}
.head-controls {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.export-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
  flex-wrap: wrap;
}
.bar-group {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.bar-right {
  min-width: 0;
}
.toggle {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-weight: 600;
  font-size: 12.5px;
  cursor: pointer;
}
.toggle input {
  accent-color: var(--accent);
  width: 15px;
  height: 15px;
}
.chips {
  display: flex;
  gap: 5px;
}
.dir-btn {
  max-width: 240px;
}
.dir-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, monospace;
  font-size: 11.5px;
}
.warn-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  background: var(--amber-soft);
  border-color: rgba(245, 158, 11, 0.35);
  color: var(--amber-text);
  flex-wrap: wrap;
}
.warn-left {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}
.dropzone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 26px 20px;
  border: 1.5px dashed var(--border-strong);
  background: linear-gradient(180deg, var(--accent-soft), var(--bg-1));
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}
.dropzone:hover,
.dropzone.dragging {
  border-color: var(--accent);
}
.drop-icon {
  width: 46px;
  height: 46px;
  border-radius: 12px;
  background: var(--accent-soft);
  color: var(--accent-text);
  display: flex;
  align-items: center;
  justify-content: center;
}
.drop-title {
  font-weight: 600;
  font-size: 14.5px;
}
.drop-hint {
  color: var(--text-2);
  font-size: 12px;
}
.empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 32px;
  color: var(--text-2);
}
.job-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.job {
  display: flex;
  flex-direction: column;
  gap: 11px;
}
.job-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.job-info {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.job-icon {
  color: var(--accent-text);
  flex-shrink: 0;
  margin-top: 2px;
}
.job-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.job-name {
  font-weight: 600;
  font-size: 14.5px;
}
.job-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-1);
  flex-wrap: wrap;
}
.job-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.job-prog {
  display: flex;
  align-items: center;
  gap: 10px;
}
.pct {
  font-size: 12px;
  color: var(--text-1);
  min-width: 36px;
  text-align: right;
}
.live-preview {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-0);
  border: 1px solid var(--border);
  font-size: 12.5px;
}
.preview-line {
  display: flex;
  gap: 10px;
}
.preview-ts {
  font-family: ui-monospace, monospace;
  color: var(--accent-text);
  flex-shrink: 0;
}
.preview-txt {
  color: var(--text-1);
}
.preview-more {
  font-size: 11.5px;
  color: var(--text-2);
}
.job-error {
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--red-soft);
  color: var(--red-text);
  font-size: 12.5px;
}
</style>
