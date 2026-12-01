<script setup lang="ts">
import { ref } from "vue";
import {
  Cpu,
  Download,
  Trash2,
  CheckCircle2,
  Thermometer,
  HardDrive,
  Zap,
  FolderOpen,
  PowerOff,
  ShieldCheck,
} from "lucide-vue-next";
import { useAppStore } from "../stores/app";
import { api } from "../lib/tauri";

const store = useAppStore();
const errorMsg = ref<string | null>(null);

async function download(modelId: string) {
  errorMsg.value = null;
  try {
    await api.downloadModel(modelId);
    await store.refreshModels();
    await store.refreshStorage();
  } catch (e: unknown) {
    errorMsg.value = String(e);
    store.notify(String(e), "error");
  }
}

async function remove(modelId: string) {
  errorMsg.value = null;
  try {
    await api.deleteModel(modelId);
    await store.refreshModels();
    await store.refreshStorage();
    store.notify("Модель удалена с диска", "info");
  } catch (e: unknown) {
    errorMsg.value = String(e);
    store.notify(String(e), "error");
  }
}

function vramPercent() {
  if (!store.gpu.vramTotalMb) return 0;
  return Math.round((store.gpu.vramUsedMb / store.gpu.vramTotalMb) * 100);
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <h1>Модели, память и GPU</h1>
        <p class="subtitle">
          Локальные ONNX-модели GigaAM v4 / v3, управление диском, VRAM и безопасностью
        </p>
      </div>
    </header>

    <div class="top-grid">
      <section class="card gpu-card">
        <div class="gpu-top">
          <div class="gpu-title">
            <div class="gpu-icon">
              <Cpu :size="22" />
            </div>
            <div>
              <div class="gpu-name">{{ store.gpu.name }}</div>
              <div class="gpu-sub">
                <span v-if="store.gpu.available">
                  Драйвер {{ store.gpu.driverVersion }} · ONNX Runtime DirectML / CUDA
                </span>
                <span v-else>Дискретная NVIDIA GPU не обнаружена — используется CPU</span>
              </div>
            </div>
          </div>

          <div v-if="store.gpu.available" class="gpu-metrics">
            <div class="metric">
              <Zap :size="14" />
              <span><strong>{{ store.gpu.utilizationPct }}%</strong></span>
            </div>
            <div class="metric">
              <Thermometer :size="14" />
              <span><strong>{{ store.gpu.temperatureC }}°C</strong></span>
            </div>
            <div class="metric">
              <HardDrive :size="14" />
              <span>
                <strong>{{ store.gpu.vramUsedMb }} / {{ store.gpu.vramTotalMb }} МБ</strong>
              </span>
            </div>
          </div>
        </div>

        <div v-if="store.gpu.available" class="vram-bar-wrap">
          <div class="progress-bar">
            <div class="progress-fill" :style="{ width: `${vramPercent()}%` }" />
          </div>
          <span class="vram-pct">{{ vramPercent() }}% VRAM</span>
        </div>
      </section>

      <section class="card storage-card">
        <div class="storage-head">
          <div class="storage-title">
            <ShieldCheck :size="18" class="ok-ic" />
            <span>Хранилище и приватность</span>
          </div>
          <span class="badge badge-green">
            {{ store.storage.portable ? "Portable" : "AppData" }}
          </span>
        </div>

        <div class="storage-path" :title="store.storage.modelsDir">
          {{ store.storage.modelsDir || "—" }}
        </div>

        <div class="storage-stats">
          <span>На диске: <strong>{{ store.storage.totalSizeMb.toFixed(0) }} МБ</strong></span>
          <span>Временные файлы: <strong>0 МБ (только RAM)</strong></span>
        </div>

        <div class="storage-actions">
          <button class="btn btn-sm" @click="store.openModelsDir()">
            <FolderOpen :size="14" /> Открыть папку
          </button>
          <button
            v-if="store.storage.loadedModelId"
            class="btn btn-sm btn-danger"
            @click="store.unloadModel()"
          >
            <PowerOff :size="14" /> Освободить VRAM/RAM
          </button>
        </div>
      </section>
    </div>

    <div v-if="errorMsg" class="err-box">{{ errorMsg }}</div>

    <div class="models-grid">
      <div
        v-for="m in store.models"
        :key="m.id"
        class="card model-card"
        :class="{ selected: store.selectedModelId === m.id }"
      >
        <div class="model-head">
          <div>
            <div class="model-name">{{ m.name }}</div>
            <div class="model-tags">
              <span class="badge badge-accent">{{ m.badge }}</span>
              <span class="badge">{{ m.languages.join(" / ") }}</span>
              <span v-if="m.punctuation" class="badge badge-green">Пунктуация</span>
              <span v-if="m.streaming" class="badge badge-amber">Streaming</span>
            </div>
          </div>
          <span v-if="m.downloaded" class="dl-ok" title="Скачана локально">
            <CheckCircle2 :size="18" />
          </span>
        </div>

        <p class="model-desc">{{ m.description }}</p>

        <div class="model-meta">
          <span>Размер: ~{{ m.totalSizeMb }} МБ</span>
          <span>VRAM: ~{{ m.vramGb }} ГБ</span>
          <span>Декодер: {{ m.decoder.toUpperCase() }}</span>
        </div>

        <div v-if="store.downloadProgress[m.id]" class="dl-prog">
          <div class="progress-bar">
            <div
              class="progress-fill"
              :style="{ width: `${store.downloadProgress[m.id].percent}%` }"
            />
          </div>
          <div class="dl-caption">
            <span>{{ store.downloadProgress[m.id].filename }}</span>
            <span>{{ Math.round(store.downloadProgress[m.id].percent) }}%</span>
          </div>
        </div>

        <div class="model-actions">
          <button
            v-if="!m.downloaded"
            class="btn btn-primary btn-sm"
            :disabled="Boolean(store.downloadProgress[m.id])"
            @click="download(m.id)"
          >
            <Download :size="14" />
            {{ store.downloadProgress[m.id] ? "Скачивание..." : "Скачать ONNX" }}
          </button>
          <template v-else>
            <button
              v-if="m.decoder !== 'vad'"
              class="btn btn-sm"
              :class="store.selectedModelId === m.id ? 'btn-primary' : ''"
              @click="store.selectedModelId = m.id"
            >
              {{ store.selectedModelId === m.id ? "Активна" : "Выбрать" }}
            </button>
            <button class="btn btn-sm btn-danger" @click="remove(m.id)">
              <Trash2 :size="14" /> Удалить
            </button>
          </template>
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
.top-grid {
  display: grid;
  grid-template-columns: 1.4fr 1fr;
  gap: 14px;
}
@media (max-width: 980px) {
  .top-grid {
    grid-template-columns: 1fr;
  }
}
.gpu-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 14px;
  background: linear-gradient(135deg, rgba(99, 102, 241, 0.12), var(--bg-1) 60%);
}
.gpu-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}
.gpu-title {
  display: flex;
  align-items: center;
  gap: 12px;
}
.gpu-icon {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: var(--accent-soft);
  color: #a5b4fc;
  display: flex;
  align-items: center;
  justify-content: center;
}
.gpu-name {
  font-weight: 700;
  font-size: 15.5px;
}
.gpu-sub {
  font-size: 12px;
  color: var(--text-1);
}
.gpu-metrics {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
}
.metric {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  color: var(--text-1);
}
.metric strong {
  color: var(--text-0);
}
.vram-bar-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
}
.vram-pct {
  font-size: 12px;
  color: var(--text-1);
  min-width: 72px;
  text-align: right;
}
.storage-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.storage-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.storage-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
}
.ok-ic {
  color: var(--green);
}
.storage-path {
  font-family: ui-monospace, monospace;
  font-size: 11.5px;
  color: var(--text-2);
  background: var(--bg-0);
  padding: 6px 8px;
  border-radius: 6px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.storage-stats {
  display: flex;
  gap: 14px;
  font-size: 12.5px;
  color: var(--text-1);
  flex-wrap: wrap;
}
.storage-stats strong {
  color: var(--text-0);
}
.storage-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.err-box {
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--red-soft);
  color: #fca5a5;
  font-size: 12.5px;
}
.models-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
  gap: 14px;
}
.model-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.model-card.selected {
  border-color: var(--accent);
}
.model-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
}
.model-name {
  font-weight: 700;
  font-size: 15px;
}
.model-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 6px;
}
.dl-ok {
  color: var(--green);
}
.model-desc {
  margin: 0;
  font-size: 13px;
  color: var(--text-1);
  flex: 1;
}
.model-meta {
  display: flex;
  gap: 12px;
  font-size: 12px;
  color: var(--text-2);
}
.dl-prog {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.dl-caption {
  display: flex;
  justify-content: space-between;
  font-size: 11.5px;
  color: var(--text-2);
}
.model-actions {
  display: flex;
  gap: 8px;
}
</style>
