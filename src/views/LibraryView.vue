<script setup lang="ts">
import { ref, computed } from "vue";
import { ask } from "@tauri-apps/plugin-dialog";
import { useRecordingStore } from "../stores/recording";
import {
  Search,
  Edit3,
  Trash2,
  FolderOpen,
  Download,
  Copy,
  CheckCircle2,
  Clock,
  FileText,
} from "lucide-vue-next";
import { useAppStore } from "../stores/app";
import { api } from "../lib/tauri";
import type { SavedTranscript } from "../types";

const store = useAppStore();
const rec = useRecordingStore();
const query = ref("");

async function removeItem(item: SavedTranscript) {
  const audio = item.audioPath?.endsWith(item.id + ".wav");
  if (!await ask(`Удалить «${item.title}» из библиотеки?${audio ? " Записанный звук тоже будет удалён." : ""} Экспортированные файлы сохранятся.`,
    { title: "Удалить запись", kind: "warning", okLabel: "Удалить", cancelLabel: "Отмена" })) return;
  try {
    await store.deleteLibraryItem(item.id);
    if (rec.last?.id === item.id) rec.clear();
  } catch (e) { store.notify(String(e), "error"); }
}

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  if (!q) return store.library;
  return store.library.filter(
    (item) =>
      item.title.toLowerCase().includes(q) ||
      item.segments.some((s) => s.text.toLowerCase().includes(q))
  );
});

async function exportItem(item: SavedTranscript) {
  const formats = store.exportFormats.length > 0 ? store.exportFormats : ["txt"];
  try {
    const res = await api.exportMulti(item.title, item.segments, formats, store.outputDir);
    await api.saveLibraryTranscript({
      ...item,
      exportedFormats: [...formats],
      exportedDir: res.outputDir,
    });
    await store.refreshLibrary();
    store.notify(
      `Сохранено: ${item.title} (${formats.map((f) => f.toUpperCase()).join(", ")})`,
      "success"
    );
  } catch (e) {
    store.notify(String(e), "error");
  }
}

async function exportAllLibrary() {
  if (filtered.value.length === 0) return;
  for (const item of filtered.value) {
    await exportItem(item);
  }
}

function fmtDate(iso: string) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString([], {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

function fmtDur(sec: number) {
  if (!sec) return "—";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function wordCount(item: SavedTranscript) {
  const txt = item.segments.map((s) => s.text.trim()).join(" ").trim();
  return txt ? txt.split(/\s+/).length : 0;
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <h1>Библиотека транскрипций</h1>
        <p class="subtitle">
          Все расшифровки автоматически сохраняются локально — ничего не теряется после закрытия
        </p>
      </div>
      <div class="head-actions">
        <button class="btn btn-sm" @click="store.openOutputDir()">
          <FolderOpen :size="14" /> Открыть папку
        </button>
        <button
          class="btn btn-sm btn-primary"
          :disabled="filtered.length === 0"
          @click="exportAllLibrary"
        >
          <Download :size="14" /> Экспортировать все ({{ filtered.length }})
        </button>
      </div>
    </header>

    <div class="card search-bar">
      <Search :size="15" class="search-ic" />
      <input
        v-model="query"
        class="input search-inp"
        placeholder="Поиск по названию файла или тексту внутри всех транскрипций..."
      />
    </div>

    <div v-if="filtered.length === 0" class="card empty">
      <FileText :size="22" />
      <span>В библиотеке пока нет записей. Завершите транскрипцию, и она появится здесь автоматически.</span>
    </div>

    <div v-else class="lib-list">
      <div v-for="item in filtered" :key="item.id" class="card lib-card">
        <div class="lib-top">
          <div class="lib-info">
            <div class="lib-title-row">
              <span class="lib-title">{{ item.title }}</span>
              <span
                v-if="item.exportedFormats.length > 0"
                class="save-pill saved"
              >
                <CheckCircle2 :size="12" />
                Сохранено ({{ item.exportedFormats.map((f) => f.toUpperCase()).join(", ") }})
              </span>
              <span v-else class="save-pill unsaved">
                <span class="save-dot" />
                Только в библиотеке
              </span>
            </div>
            <div class="lib-meta">
              <span><Clock :size="12" /> {{ fmtDate(item.updatedAt) }}</span>
              <span>Длительность: {{ fmtDur(item.durationSec) }}</span>
              <span>Слов: {{ wordCount(item) }}</span>
              <span v-if="item.modelId" class="badge">{{ item.modelId }}</span>
            </div>
          </div>

          <div class="lib-actions">
            <button
              class="btn btn-sm btn-primary"
              @click="
                store.openInEditor(item.title, item.segments, item.audioPath, {
                  id: item.id,
                  modelId: item.modelId,
                  durationSec: item.durationSec,
                  savedFormats: item.exportedFormats,
                  savedDir: item.exportedDir,
                })
              "
            >
              <Edit3 :size="14" /> Открыть
            </button>
            <button
              class="btn btn-sm"
              title="Экспортировать в выбранные форматы"
              @click="exportItem(item)"
            >
              <Download :size="14" /> Сохранить
            </button>
            <button
              class="btn btn-sm"
              title="Копировать текст"
              @click="store.copyTranscript(item.segments)"
            >
              <Copy :size="14" />
            </button>
            <button
              v-if="item.exportedDir"
              class="btn btn-sm"
              title="Открыть папку с файлами"
              @click="store.openOutputDir(item.exportedDir)"
            >
              <FolderOpen :size="14" />
            </button>
            <button
              class="btn btn-sm btn-danger"
              title="Удалить из библиотеки"
              @click="removeItem(item)"
            >
              <Trash2 :size="14" />
            </button>
          </div>
        </div>

        <div v-if="item.segments.length > 0" class="lib-snippet">
          {{ item.segments.slice(0, 2).map((s) => s.text).join(" ") }}
        </div>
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
  gap: 14px;
  flex-wrap: wrap;
}
h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
}
.subtitle {
  margin: 4px 0 0;
  color: var(--text-1);
  font-size: 13px;
}
.head-actions {
  display: flex;
  gap: 8px;
}
.search-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
}
.search-ic {
  color: var(--text-2);
}
.search-inp {
  flex: 1;
}
.empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 48px;
  color: var(--text-2);
}
.lib-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.lib-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.lib-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.lib-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.lib-title {
  font-weight: 700;
  font-size: 15px;
}
.lib-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 5px;
  font-size: 12px;
  color: var(--text-2);
  flex-wrap: wrap;
}
.lib-meta span {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.lib-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.lib-snippet {
  font-size: 12.5px;
  color: var(--text-1);
  background: var(--bg-0);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 8px 11px;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
