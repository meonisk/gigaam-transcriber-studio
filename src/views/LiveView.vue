<script setup lang="ts">
import { Radio, Square, RefreshCw, Edit3, Trash2, Volume2 } from "lucide-vue-next";
import { useAppStore } from "../stores/app";
import { api } from "../lib/tauri";

const store = useAppStore();

async function toggleLive() {
  store.liveError = null;
  if (store.liveActive) {
    await api.stopLive();
    store.liveActive = false;
  } else {
    try {
      await api.startLive(
        store.selectedAudioDevice,
        store.selectedModelId,
        store.selectedDevice
      );
      store.liveActive = true;
    } catch (e: unknown) {
      store.liveError = String(e);
      store.liveActive = false;
    }
  }
}

function clearLive() {
  store.liveSegments = [];
  store.liveElapsed = 0;
}

function fmtTime(sec: number) {
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <h1>Live-транскрипция</h1>
        <p class="subtitle">
          Захват системного звука (WASAPI Loopback) или микрофона в реальном времени
        </p>
      </div>
      <div class="head-actions">
        <button
          v-if="store.liveSegments.length > 0"
          class="btn"
          @click="store.openInEditor('Live-сессия', store.liveSegments, null)"
        >
          <Edit3 :size="15" /> Открыть в редакторе
        </button>
        <button
          v-if="store.liveSegments.length > 0"
          class="btn"
          @click="clearLive"
        >
          <Trash2 :size="15" /> Очистить
        </button>
      </div>
    </header>

    <div class="card controls">
      <div class="field">
        <label>Источник звука</label>
        <div class="row">
          <select
            v-model="store.selectedAudioDevice"
            class="select grow"
            :disabled="store.liveActive"
          >
            <option v-for="d in store.audioDevices" :key="d.id" :value="d.id">
              {{ d.name }}
            </option>
          </select>
          <button
            class="btn"
            title="Обновить список устройств"
            :disabled="store.liveActive"
            @click="store.refreshAudioDevices()"
          >
            <RefreshCw :size="15" />
          </button>
        </div>
      </div>

      <div class="meter-row">
        <button
          class="btn"
          :class="store.liveActive ? 'btn-danger' : 'btn-primary'"
          @click="toggleLive"
        >
          <Square v-if="store.liveActive" :size="16" />
          <Radio v-else :size="16" />
          {{ store.liveActive ? "Остановить запись" : "Начать Live-запись" }}
        </button>

        <div class="vu-wrap">
          <Volume2 :size="16" class="vu-icon" />
          <div class="vu-bar">
            <div
              class="vu-fill"
              :class="{ speaking: store.liveSpeaking }"
              :style="{ width: `${Math.min(100, store.liveRms * 100)}%` }"
            />
          </div>
          <span
            class="badge"
            :class="store.liveSpeaking ? 'badge-green' : ''"
          >
            {{ store.liveActive ? (store.liveSpeaking ? "Речь" : "Тишина") : "Ожидание" }}
          </span>
          <span class="timer">{{ fmtTime(store.liveElapsed) }}</span>
        </div>
      </div>

      <div v-if="store.liveError" class="err-box">{{ store.liveError }}</div>
    </div>

    <div class="card feed">
      <div v-if="store.liveSegments.length === 0" class="feed-empty">
        Запустите Live-запись — распознанные фразы появятся здесь в реальном времени.
      </div>
      <div v-else class="seg-list">
        <div v-for="seg in store.liveSegments" :key="seg.id" class="seg-item">
          <span class="seg-ts">{{ fmtTime(seg.start) }}</span>
          <span class="seg-text">{{ seg.text }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 18px;
  height: 100%;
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
.controls {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.field label {
  font-size: 12px;
  color: var(--text-1);
  font-weight: 500;
}
.row {
  display: flex;
  gap: 8px;
}
.grow {
  flex: 1;
}
.meter-row {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}
.vu-wrap {
  flex: 1;
  min-width: 240px;
  display: flex;
  align-items: center;
  gap: 10px;
}
.vu-icon {
  color: var(--text-2);
}
.vu-bar {
  flex: 1;
  height: 8px;
  border-radius: 999px;
  background: var(--bg-3);
  overflow: hidden;
}
.vu-fill {
  height: 100%;
  background: var(--accent);
  transition: width 0.08s linear;
}
.vu-fill.speaking {
  background: var(--green);
}
.timer {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  color: var(--text-1);
}
.err-box {
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--red-soft);
  color: #fca5a5;
  font-size: 12.5px;
}
.feed {
  flex: 1;
  overflow-y: auto;
  min-height: 260px;
}
.feed-empty {
  color: var(--text-2);
  text-align: center;
  padding: 48px 16px;
}
.seg-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.seg-item {
  display: flex;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-2);
}
.seg-ts {
  font-family: ui-monospace, monospace;
  font-size: 12px;
  color: #a5b4fc;
  flex-shrink: 0;
  padding-top: 2px;
}
.seg-text {
  color: var(--text-0);
}
</style>
