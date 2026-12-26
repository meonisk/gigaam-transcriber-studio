<script setup lang="ts">
import { onMounted } from "vue";
import {
  FileAudio,
  Library,
  Radio,
  Keyboard,
  Edit3,
  Cpu,
  AudioWaveform,
  PowerOff,
  Sun,
  Moon,
} from "lucide-vue-next";
import { useAppStore } from "./stores/app";
import TranscribeView from "./views/TranscribeView.vue";
import LibraryView from "./views/LibraryView.vue";
import LiveView from "./views/LiveView.vue";
import EditorView from "./views/EditorView.vue";
import ModelsView from "./views/ModelsView.vue";

import { useRecordingStore } from "./stores/recording";
import DictationView from "./views/DictationView.vue";

const store = useAppStore();
const rec = useRecordingStore();

onMounted(async () => {
  await store.init();
  await rec.init();
});

const navItems = [
  { id: "transcribe", label: "Транскрипция", icon: FileAudio },
  { id: "library", label: "Библиотека", icon: Library },
  { id: "live", label: "Live-запись", icon: Radio },
  { id: "dictation", label: "Диктовка", icon: Keyboard },
  { id: "editor", label: "Редактор", icon: Edit3 },
  { id: "models", label: "Модели и GPU", icon: Cpu },
] as const;
</script>

<template>
  <div class="shell">
    <aside class="sidebar">
      <div class="brand-row">
        <div class="brand">
          <div class="brand-logo">
            <AudioWaveform :size="20" />
          </div>
          <div>
            <div class="brand-name">GigaAM</div>
            <div class="brand-ver" :title="store.storage.dataDir">{{ store.storage.portable ? "Studio · Portable" : "Transcriber Studio" }}</div>
          </div>
        </div>
        <button
          class="icon-btn"
          :title="store.theme === 'dark' ? 'Светлая тема' : 'Тёмная тема'"
          @click="store.toggleTheme()"
        >
          <Sun v-if="store.theme === 'dark'" :size="15" />
          <Moon v-else :size="15" />
        </button>
      </div>

      <nav class="nav">
        <button
          v-for="item in navItems"
          :key="item.id"
          class="nav-btn"
          :class="{ active: store.activeTab === item.id }"
          @click="store.activeTab = item.id"
        >
          <component :is="item.icon" :size="17" />
          <span class="nav-label">{{ item.label }}</span>
          <span
            v-if="item.id === 'transcribe' && store.pendingCount > 0"
            class="nav-badge"
          >
            {{ store.pendingCount }}
          </span>
          <span
            v-else-if="item.id === 'transcribe' && store.unsavedJobsCount > 0"
            class="unsaved-dot"
            title="Есть несохранённые результаты"
          />
          <span
            v-if="item.id === 'library' && store.library.length > 0"
            class="nav-badge subtle"
          >
            {{ store.library.length }}
          </span>
          <span
            v-if="item.id === 'live' && rec.active"
            class="rec-dot"
            title="Идёт Live-запись"
          />
          <span
            v-if="item.id === 'editor' && store.editorDirty && store.editorSegments.length > 0"
            class="unsaved-dot"
            title="Есть несохранённые правки"
          />
        </button>
      </nav>

      <div class="sidebar-footer">
        <button v-if="rec.active" class="btn btn-danger" @click="store.activeTab = 'live'">
          <Radio :size="15" /> {{ rec.phase === "finishing" ? "Обработка…" : rec.dictation ? "Идёт диктовка" : "К записи" }}
        </button>
        <div v-if="store.storage.loadedModelId && !rec.busy" class="mem-pill">
          <div class="mem-info">
            <div class="mem-title">{{ store.storage.loadedModelId }}</div>
            <div class="mem-sub">{{ store.storage.loadedProvider }}</div>
          </div>
          <button
            class="icon-btn"
            title="Выгрузить модель из VRAM/RAM"
            @click="store.unloadModel()"
          >
            <PowerOff :size="14" />
          </button>
        </div>

        <div class="status-pill">
          <span class="dot" :class="{ online: store.gpu.available }" />
          <div class="status-text">
            <div class="status-title">
              {{ store.gpu.available ? store.gpu.name : "Система" }}
            </div>
            <div class="status-sub">
              <template v-if="store.gpu.available">
                VRAM {{ store.gpu.vramUsedMb }}/{{ store.gpu.vramTotalMb }} МБ ·
                {{ store.gpu.utilizationPct }}%
              </template>
              <template v-else>ONNX Runtime · GGUF</template>
            </div>
          </div>
        </div>
      </div>
    </aside>

    <main class="content">
      <TranscribeView v-if="store.activeTab === 'transcribe'" />
      <LibraryView v-else-if="store.activeTab === 'library'" />
      <LiveView v-else-if="store.activeTab === 'live'" />
      <DictationView v-else-if="store.activeTab === 'dictation'" />
      <EditorView v-else-if="store.activeTab === 'editor'" />
      <ModelsView v-else-if="store.activeTab === 'models'" />
    </main>

    <div class="toast-stack" aria-live="polite">
      <div
        v-for="t in store.toasts"
        :key="t.id"
        class="toast"
        :class="`toast-${t.kind}`"
      >
        {{ t.text }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.shell {
  display: flex;
  height: 100vh;
  overflow: hidden;
}
.sidebar {
  width: clamp(204px, 19vw, 248px);
  flex-shrink: 0;
  background: var(--bg-1);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  padding: 16px 12px;
  gap: 16px;
}
.brand-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 6px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
}
.brand-logo {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: var(--accent);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
}
.brand-name {
  font-weight: 800;
  font-size: 15.5px;
  letter-spacing: -0.02em;
}
.brand-ver {
  font-size: 11px;
  color: var(--text-2);
}
.nav {
  display: flex;
  flex-direction: column;
  gap: 3px;
  flex: 1;
}
.nav-btn {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 11px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-1);
  font-weight: 500;
  cursor: pointer;
  text-align: left;
  transition: all 0.14s;
}
.nav-label {
  flex: 1;
}
.nav-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--accent);
  color: #fff;
}
.nav-badge.subtle {
  background: var(--bg-3);
  color: var(--text-1);
}
.unsaved-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--amber);
  box-shadow: 0 0 8px rgba(245, 158, 11, 0.7);
}
.rec-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--red);
  box-shadow: 0 0 8px var(--red);
  animation: pulse 1.2s infinite;
}
@keyframes pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.35; }
}
.nav-btn:hover {
  background: var(--bg-2);
  color: var(--text-0);
}
.nav-btn.active {
  background: var(--accent-soft);
  color: var(--accent-text);
  border-color: rgba(99, 102, 241, 0.28);
}
.sidebar-footer {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
}
.mem-pill {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--accent-soft);
  border: 1px solid rgba(99, 102, 241, 0.25);
}
.mem-info {
  overflow: hidden;
}
.mem-title {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--accent-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mem-sub {
  font-size: 10.5px;
  color: var(--text-2);
}
.icon-btn {
  border: 1px solid var(--border);
  background: var(--bg-2);
  color: var(--text-1);
  border-radius: 7px;
  width: 28px;
  height: 28px;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: all 0.14s;
}
.icon-btn:hover {
  background: var(--bg-3);
  color: var(--text-0);
}
.status-pill {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-2);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--amber);
  flex-shrink: 0;
}
.dot.online {
  background: var(--green);
  box-shadow: 0 0 8px rgba(16, 185, 129, 0.7);
}
.status-text {
  overflow: hidden;
}
.status-title {
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.status-sub {
  font-size: 11px;
  color: var(--text-2);
}
.content {
  flex: 1;
  min-width: 0;
  overflow-y: auto;
  padding: 22px 26px;
}
.toast-stack {
  position: fixed;
  right: 20px;
  bottom: 20px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  z-index: 999;
  pointer-events: none;
}
.toast {
  padding: 10px 14px;
  border-radius: var(--radius-sm);
  background: var(--bg-1);
  border: 1px solid var(--border-strong);
  color: var(--text-0);
  font-size: 13px;
  box-shadow: var(--shadow);
  max-width: 380px;
}
.toast-success {
  border-color: rgba(16, 185, 129, 0.45);
  color: var(--green-text);
}
.toast-error {
  border-color: rgba(239, 68, 68, 0.45);
  color: var(--red-text);
}
</style>
