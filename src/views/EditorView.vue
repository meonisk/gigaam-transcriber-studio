<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch } from "vue";
import {
  Search,
  Save,
  User,
  Play,
  Pause,
  Copy,
  CheckCircle2,
  FolderOpen,
  Replace,
  Merge,
  Trash2,
} from "lucide-vue-next";
import { useAppStore, ALL_FORMATS } from "../stores/app";
import { api } from "../lib/tauri";

const store = useAppStore();
const search = ref("");
const replaceWith = ref("");
const showReplace = ref(false);
const searchInput = ref<HTMLInputElement | null>(null);
const audioEl = ref<HTMLAudioElement | null>(null);
const currentTime = ref(0);
const playing = ref(false);
const renameFrom = ref("");
const renameTo = ref("");

function onKeyDown(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
    e.preventDefault();
    searchInput.value?.focus();
  } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    e.preventDefault();
    store.saveEditorNow();
  }
}

onMounted(() => window.addEventListener("keydown", onKeyDown));
onUnmounted(() => window.removeEventListener("keydown", onKeyDown));

const audioSrc = ref("");
const audioError = ref("");
watch(() => [store.editorAudioPath, store.editorId] as const, async ([path, id], _, onCleanup) => {
  audioSrc.value = audioError.value = "";
  playing.value = false;
  currentTime.value = 0;
  if (!path || !id) return;
  const url = api.fileUrl(path);
  if (!url.startsWith("asset://")) {
    audioSrc.value = url;
    return;
  }
  // GStreamer can play a local blob, but cannot resolve an asset:// URL.
  let disposed = false;
  let blobUrl = "";
  onCleanup(() => {
    disposed = true;
    if (blobUrl) URL.revokeObjectURL(blobUrl);
  });
  try {
    const bytes = await api.editorAudio(id);
    if (disposed) return;
    const types: Record<string, string> = {
      wav: "audio/wav", mp3: "audio/mpeg", flac: "audio/flac", ogg: "audio/ogg",
      m4a: "audio/mp4", aac: "audio/aac", mp4: "video/mp4", webm: "video/webm", mkv: "video/x-matroska",
    };
    const type = types[path.split(".").pop()!.toLowerCase()];
    blobUrl = URL.createObjectURL(new Blob([bytes], { type }));
    audioSrc.value = blobUrl;
  } catch (e) {
    if (!disposed) audioError.value = String(e);
  }
}, { immediate: true });

const speakers = computed(() => {
  const set = new Set<string>();
  for (const s of store.editorSegments) {
    if (s.speaker) set.add(s.speaker);
  }
  return Array.from(set);
});

const stats = computed(() => {
  const segs = store.editorSegments;
  const full = segs.map((s) => s.text.trim()).join(" ").trim();
  const words = full ? full.split(/\s+/).length : 0;
  return { segments: segs.length, words, chars: full.length };
});

const filteredSegments = computed(() => {
  const q = search.value.trim().toLowerCase();
  if (!q) return store.editorSegments;
  return store.editorSegments.filter(
    (s) =>
      s.text.toLowerCase().includes(q) ||
      (s.speaker && s.speaker.toLowerCase().includes(q))
  );
});

function seekTo(sec: number) {
  if (!audioEl.value) return;
  audioEl.value.currentTime = sec;
  audioEl.value.play();
}

function togglePlay() {
  if (!audioEl.value) return;
  if (audioEl.value.paused) {
    audioEl.value.play();
  } else {
    audioEl.value.pause();
  }
}

function applyRenameSpeaker() {
  if (!renameFrom.value || !renameTo.value.trim()) return;
  const target = renameTo.value.trim();
  for (const s of store.editorSegments) {
    if (s.speaker === renameFrom.value) {
      s.speaker = target;
    }
  }
  store.markEditorDirty();
  store.notify(`Спикер переименован в «${target}»`, "success");
  renameFrom.value = "";
  renameTo.value = "";
}

function replaceAll() {
  const find = search.value;
  if (!find) return;
  let count = 0;
  const re = new RegExp(find.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
  for (const s of store.editorSegments) {
    if (re.test(s.text)) {
      s.text = s.text.replace(re, replaceWith.value);
      count++;
    }
  }
  if (count > 0) {
    store.markEditorDirty();
    store.notify(`Заменено в сегментах: ${count}`, "success");
  }
}

function mergeWithNext(id: string) {
  const idx = store.editorSegments.findIndex((s) => s.id === id);
  if (idx < 0 || idx >= store.editorSegments.length - 1) return;
  const cur = store.editorSegments[idx];
  const next = store.editorSegments[idx + 1];
  cur.end = next.end;
  cur.text = `${cur.text.trim()} ${next.text.trim()}`.trim();
  store.editorSegments.splice(idx + 1, 1);
  store.markEditorDirty();
}

function deleteSegment(id: string) {
  store.editorSegments = store.editorSegments.filter((s) => s.id !== id);
  store.markEditorDirty();
}

function fmtTs(sec: number) {
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function isActiveSeg(start: number, end: number) {
  return currentTime.value >= start && currentTime.value <= end;
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div class="title-col">
        <div class="title-row">
          <h1>{{ store.editorTitle }}</h1>
          <span
            v-if="store.editorSegments.length > 0"
            class="save-pill"
            :class="store.editorDirty ? 'unsaved' : 'saved'"
          >
            <CheckCircle2 v-if="!store.editorDirty" :size="13" />
            <span v-else class="save-dot" />
            <template v-if="store.editorDirty">Есть несохранённые правки</template>
            <template v-else>
              Сохранено {{ store.editorLastSavedAt || "" }}
              <template v-if="store.editorSavedFormats.length > 0">
                ({{ store.editorSavedFormats.map((f) => f.toUpperCase()).join(", ") }})
              </template>
            </template>
          </span>
        </div>
        <p class="subtitle">
          Сегментов: {{ stats.segments }} · Слов: {{ stats.words }} · Символов: {{ stats.chars }} · Ctrl+S — сохранить · Ctrl+F — поиск
        </p>
      </div>

      <div class="export-btns">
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
        <button
          class="btn btn-sm btn-primary"
          :disabled="store.editorSegments.length === 0"
          @click="store.saveEditorNow()"
        >
          <Save :size="14" /> Сохранить (Ctrl+S)
        </button>
        <button
          v-if="store.editorSavedDir"
          class="btn btn-sm"
          title="Открыть папку с сохранёнными файлами"
          @click="store.openOutputDir(store.editorSavedDir)"
        >
          <FolderOpen :size="14" />
        </button>
        <button
          class="btn btn-sm"
          :disabled="store.editorSegments.length === 0"
          title="Скопировать весь текст"
          @click="store.copyTranscript(store.editorSegments)"
        >
          <Copy :size="14" />
        </button>
      </div>
    </header>

    <div v-if="audioSrc" class="card player-card">
      <button class="btn btn-primary btn-sm" @click="togglePlay">
        <Pause v-if="playing" :size="15" />
        <Play v-else :size="15" />
      </button>
      <audio
        ref="audioEl"
        :src="audioSrc"
        controls
        class="audio-el"
        @timeupdate="currentTime = ($event.target as HTMLAudioElement).currentTime"
        @play="playing = true"
        @pause="playing = false"
        @error="audioError = 'Не удалось воспроизвести запись. Проверьте путь к файлу и поддержку формата.'"
      />
    </div>
    <p v-if="audioError" class="subtitle">{{ audioError }}</p>

    <div class="card toolbar">
      <div class="search-box">
        <Search :size="15" class="search-icon" />
        <input
          ref="searchInput"
          v-model="search"
          class="input search-input"
          placeholder="Поиск по тексту или спикеру (Ctrl+F)..."
        />
        <button
          class="btn btn-sm btn-ghost"
          title="Найти и заменить"
          @click="showReplace = !showReplace"
        >
          <Replace :size="14" /> Замена
        </button>
      </div>

      <div v-if="speakers.length > 0" class="rename-box">
        <User :size="15" class="search-icon" />
        <select v-model="renameFrom" class="select">
          <option value="">Спикер...</option>
          <option v-for="sp in speakers" :key="sp" :value="sp">{{ sp }}</option>
        </select>
        <input
          v-model="renameTo"
          class="input"
          placeholder="Новое имя"
          style="width: 130px"
        />
        <button class="btn btn-sm" @click="applyRenameSpeaker">Переименовать</button>
      </div>

      <div v-if="showReplace" class="replace-row">
        <input
          v-model="replaceWith"
          class="input search-input"
          placeholder="Заменить найденное на..."
        />
        <button class="btn btn-sm btn-primary" :disabled="!search" @click="replaceAll">
          Заменить везде
        </button>
      </div>
    </div>

    <div v-if="store.editorSegments.length === 0" class="card empty">
      Нет открытого транскрипта. Откройте запись из «Библиотеки» или завершите транскрипцию.
    </div>

    <div v-else class="seg-list">
      <div
        v-for="seg in filteredSegments"
        :key="seg.id"
        class="seg-card card"
        :class="{ active: audioSrc && isActiveSeg(seg.start, seg.end) }"
      >
        <div class="seg-head">
          <div class="seg-left">
            <button class="ts-btn" @click="seekTo(seg.start)">
              {{ fmtTs(seg.start) }} – {{ fmtTs(seg.end) }}
            </button>
            <input
              v-model="seg.speaker"
              class="speaker-input"
              placeholder="Спикер"
              @input="store.markEditorDirty()"
            />
          </div>
          <div class="seg-tools">
            <button
              class="btn btn-sm btn-ghost"
              title="Объединить со следующим сегментом"
              @click="mergeWithNext(seg.id)"
            >
              <Merge :size="13" />
            </button>
            <button
              class="btn btn-sm btn-ghost"
              title="Удалить сегмент"
              @click="deleteSegment(seg.id)"
            >
              <Trash2 :size="13" />
            </button>
          </div>
        </div>
        <textarea
          v-model="seg.text"
          class="seg-textarea"
          rows="2"
          @input="store.markEditorDirty()"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
h1 {
  margin: 0;
  font-size: 21px;
  font-weight: 700;
}
.subtitle {
  margin: 4px 0 0;
  color: var(--text-1);
  font-size: 12.5px;
}
.export-btns {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.chips {
  display: flex;
  gap: 4px;
}
.player-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
}
.audio-el {
  flex: 1;
  height: 36px;
}
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 14px;
}
.search-box,
.rename-box {
  display: flex;
  align-items: center;
  gap: 8px;
}
.search-box {
  flex: 1;
  min-width: 240px;
}
.replace-row {
  width: 100%;
  display: flex;
  gap: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--border);
}
.search-icon {
  color: var(--text-2);
}
.search-input {
  flex: 1;
}
.empty {
  text-align: center;
  padding: 48px;
  color: var(--text-2);
}
.seg-list {
  display: flex;
  flex-direction: column;
  gap: 9px;
}
.seg-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 11px 14px;
  transition: border-color 0.14s;
}
.seg-card.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.seg-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
.seg-left,
.seg-tools {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ts-btn {
  background: var(--accent-soft);
  color: var(--accent-text);
  border: none;
  border-radius: 6px;
  padding: 3px 8px;
  font-family: ui-monospace, monospace;
  font-size: 12px;
  cursor: pointer;
}
.speaker-input {
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 2px 8px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-1);
  width: 150px;
}
.speaker-input:hover,
.speaker-input:focus {
  border-color: var(--border-strong);
  background: var(--bg-0);
  outline: none;
}
.seg-textarea {
  width: 100%;
  resize: vertical;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 6px 8px;
  color: var(--text-0);
  line-height: 1.5;
}
.seg-textarea:hover,
.seg-textarea:focus {
  border-color: var(--border);
  background: var(--bg-0);
  outline: none;
}
</style>
