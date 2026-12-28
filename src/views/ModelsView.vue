<script setup lang="ts">
import { computed, ref } from "vue";
import { Check, Download, FolderOpen, Trash2, Search, Cpu, HardDrive, Languages } from "lucide-vue-next";
import { ask } from "@tauri-apps/plugin-dialog";
import { useAppStore } from "../stores/app";
import { useRecordingStore } from "../stores/recording";
import { api } from "../lib/tauri";
import { languageName } from "../lib/languages";
import type { ModelSpec } from "../types";

const store = useAppStore();
const recording = useRecordingStore();
const query = ref("");
const installed = ref(false);
const error = ref("");
const expanded = ref(false);
const titles = ["GigaAM", "Telegram TinyASR", "Другие модели", "Определение речи"];
const group = (m: ModelSpec) => m.family === "GigaAM" ? 0 : m.decoder === "tinyasr" ? 1 : m.decoder === "vad" ? 3 : 2;
const languageNames = (m: ModelSpec) => m.languages.map(languageName).join(", ");
const sections = computed(() => {
  const q = query.value.trim().toLowerCase();
  const matches = store.models.filter(m => (!installed.value || m.downloaded) &&
    (!q || [m.name, titles[group(m)], ...m.languages, languageNames(m), m.badge, m.description].join(" ").toLowerCase().includes(q)));
  return titles.map((title, index) => {
    const all = matches.filter(m => group(m) === index);
    const collapsible = index === 1 && !q && !installed.value && all.some(m => !m.downloaded && m.id !== "tinyasr-en-ru-uk");
    const items = collapsible && !expanded.value ? all.filter(m => m.downloaded || m.id === "tinyasr-en-ru-uk") : all;
    return { title, items, count: all.length, collapsible };
  })
    .filter(s => s.items.length);
});
function size(mb: number) {
  return mb >= 1024 ? (mb / 1024).toFixed(1) + " ГБ" : Math.round(mb) + " МБ";
}
function devices(m: ModelSpec) {
  if (m.decoder === "vad" || m.decoder === "tinyasr") return "CPU";
  if (m.decoder === "gguf") return store.gpu.providers.includes("vulkan") ? "Vulkan · CPU" : "CPU";
  return store.gpu.providers.includes("directml") ? "DirectML · CUDA · CPU" : "CUDA · CPU";
}
async function download(m: ModelSpec) {
  error.value = "";
  store.downloadProgress[m.id] = { percent: 0, filename: m.files[0].filename };
  try {
    await api.downloadModel(m.id);
    await store.refreshModels();
    if (m.decoder !== "vad" && !store.activeModel?.downloaded && !recording.busy) store.selectedModelId = m.id;
    await store.refreshStorage();
  } catch (e) {
    if (String(e) === "cancelled") {
      store.notify("Загрузка отменена");
      return;
    }
    error.value = String(e);
    store.notify(String(e), "error");
  } finally { delete store.downloadProgress[m.id]; }
}
async function remove(m: ModelSpec) {
  if (!await ask("Удалить файлы модели «" + m.name + "» с диска?", { kind: "warning" })) return;
  error.value = "";
  try {
    await api.deleteModel(m.id);
    await store.refreshModels();
    await store.refreshStorage();
    if (m.id === store.selectedModelId) {
      store.selectedModelId = store.asrModels.find(model => model.downloaded)?.id || store.asrModels[0].id;
    }
  } catch (e) { error.value = String(e); }
}
</script>

<template>
  <div class="catalog">
    <header>
      <h1>Модели и GPU</h1>
      <div class="row">
        <button class="btn btn-sm" @click="store.openModelsDir" :title="store.storage.modelsDir">
          <FolderOpen :size="15" /> Папка моделей
        </button>
        <button v-if="store.storage.loadedModelId" class="btn btn-sm" :disabled="recording.busy" @click="store.unloadModel">
          Выгрузить из памяти
        </button>
      </div>
    </header>
    <div class="row hardware">
      <Cpu :size="16" /> {{ store.gpu.available ? store.gpu.name : "Автовыбор ускорения" }}
      <template v-if="store.gpu.available">
        <span>{{ store.gpu.vramUsedMb }} / {{ store.gpu.vramTotalMb }} МБ VRAM · {{ store.gpu.utilizationPct }}% · {{ store.gpu.temperatureC }} °C</span>
      </template>
      <span class="space"><HardDrive :size="14" /> {{ size(store.storage.totalSizeMb) }} на диске</span>
    </div>
    <section class="guide">
      <strong>Как выбрать модель</strong>
      <p v-if="store.storage.portable">В режиме Portable модели, история и настройки хранятся рядом с программой. Для переноса закройте её и скопируйте папку целиком.</p>
      <p>Для русской диктовки начните с GigaAM v4. Для Live на CPU попробуйте TinyASR. Для нескольких европейских языков подойдёт Parakeet Ultra. Для перевода на английский выберите Canary или Whisper Large v3.</p>
      <p>В списке указан размер загрузки. На время работы нужна дополнительная память. Фактическое устройство появится при распознавании.</p>
    </section>
    <div class="row filters">
      <label class="search"><Search :size="16" /><input v-model="query" type="search" placeholder="Поиск по модели или языку" aria-label="Поиск по модели или языку" /></label>
      <label><input type="checkbox" v-model="installed"> Только скачанные</label>
    </div>
    <p role="alert" v-if="error" class="error">{{ error }}</p>
    <section v-for="section in sections" :key="section.title">
      <h2>{{ section.title }} <span>{{ section.count }}</span></h2>
      <div class="list">
        <article v-for="m in section.items" :key="m.id" :class="{ active: m.downloaded && store.selectedModelId === m.id }">
          <div class="info">
            <div class="row name">
              <strong>{{ m.name }}</strong>
              <span class="hint">{{ m.badge }}</span>
            </div>
            <p v-if="m.decoder === 'tinyasr' && m.id !== 'tinyasr-en-ru-uk'">{{ languageNames(m) }}</p>
            <p v-else>{{ m.description }}</p>
            <div class="row meta">
              <span>{{ devices(m) }}</span>
              <span>{{ m.decoder === "gguf" ? "GGUF Q8" : m.decoder === "tinyasr" ? "INT4 · Silero в комплекте" : "ONNX" }}</span>
              <details v-if="m.decoder !== 'tinyasr' && m.languages.length > 2">
                <summary :title="languageNames(m)"><Languages :size="13" /> {{ m.languages.length }} яз.{{ m.languages.includes("ru") ? " · вкл. русский" : "" }}</summary>
                <p>{{ languageNames(m) }}</p>
              </details>
              <span v-else-if="m.decoder !== 'tinyasr' && m.languages.length">{{ m.languages.join(" / ").toUpperCase() }}</span>
            </div>
            <div v-if="store.downloadProgress[m.id]" class="progress-bar">
              <div class="progress-fill" :style="{ width: store.downloadProgress[m.id].percent + '%' }"></div>
            </div>
          </div>
          <div class="size">{{ size(m.totalSizeMb) }}</div>
          <div class="row actions">
            <button v-if="store.downloadProgress[m.id]" class="btn btn-sm" @click="api.cancelDownload(m.id)">
              {{ Math.floor(store.downloadProgress[m.id].percent) }}% · Отмена
            </button>
            <button v-else-if="!m.downloaded" class="btn btn-sm" :class="{ 'btn-primary': m.id === store.selectedModelId }" @click="download(m)">
              <Download :size="14" /> Скачать
            </button>
            <template v-else>
              <span class="selected" v-if="m.decoder === 'vad' || m.id === store.selectedModelId"><Check :size="15"/> {{ m.decoder === "vad" ? "Включён" : "Выбрана" }}</span>
              <button v-else class="btn btn-sm" :disabled="recording.busy" @click="store.selectedModelId = m.id">Выбрать</button>
              <button class="btn btn-sm btn-ghost remove" :aria-label="'Удалить ' + m.name" title="Удалить модель" :disabled="recording.busy" @click="remove(m)">
                <Trash2 :size="15" />
              </button>
            </template>
          </div>
        </article>
      </div>
      <button v-if="section.collapsible" class="btn btn-sm packs" :aria-expanded="expanded" @click="expanded = !expanded">
        <Languages :size="15" /> {{ expanded ? "Свернуть список" : "Все языковые пакеты TinyASR (" + section.count + ")" }}
      </button>
    </section>
    <p v-if="!sections.length">Моделей по этому запросу нет. Измените поиск или снимите фильтр.</p>
  </div>
</template>

<style scoped>
.catalog { display: flex; flex-direction: column; gap: 18px; padding-bottom: 32px; max-width: 1220px; }
header, .row, .search, .selected, .space, summary { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; }
header, .filters { justify-content: space-between; }
h1, h2, p { margin: 0; }
h1 { font-size: 23px; letter-spacing: -.025em; }
h2 { font-size: 16px; margin-bottom: 10px; }
h2 span { font-size: 12px; color: var(--text-1); margin-left: 5px; }
.packs { margin-top: 9px; }
p, .hardware, .size, .filters { font-size: 13px; color: var(--text-1); }
.hardware { margin-top: -6px; }
.hardware span { font-size: 12px; }
.space { margin-left: auto; }
.guide { padding: 3px 14px; border-left: 3px solid var(--accent); }
.guide p { margin-top: 4px; max-width: 100ch; }
.filters { gap: 20px; }
.search { flex: 1; background: var(--bg-1); border-radius: var(--radius-sm); border: 1px solid var(--border-strong); padding: 7px 12px; }
.search input { background: transparent; border: 0; flex: 1; color: var(--text-0); outline: 0; }
.search:focus-within { border-color: var(--accent); }
.list { border: 1px solid var(--border); background: var(--bg-1); border-radius: var(--radius); overflow: hidden; }
article { display: grid; align-items: center; gap: 18px; grid-template-columns: minmax(0, 1fr) 74px 128px; padding: 15px 16px; }
article + article { border-top: 1px solid var(--border); }
article.active { background: var(--accent-soft); box-shadow: inset 3px 0 var(--accent); }
.name { font-size: 14.5px; }
.hint { color: var(--accent-text); font-size: 12px; font-weight: 500; }
.info p { margin-top: 4px; }
.meta { margin-top: 7px; color: var(--text-1); font-size: 11.5px; gap: 12px; }
summary { cursor: pointer; gap: 5px; text-decoration: underline dotted; text-underline-offset: 3px; }
summary:hover { color: var(--accent-text); }
.size { font-variant-numeric: tabular-nums; text-align: right; white-space: nowrap; }
.actions { justify-content: flex-end; gap: 4px; }
.selected { font-weight: 600; color: var(--green-text); font-size: 12.5px; gap: 4px; }
.remove:hover, .error { color: var(--red-text); }
.progress-bar { margin-top: 10px; }
@media (max-width: 1080px) {
  article { grid-template-columns: minmax(0, 1fr) 126px; gap: 6px 12px; }
  .info { grid-row: span 2; }
  .size { align-self: end; }
  .actions { align-self: start; }
}
</style>
