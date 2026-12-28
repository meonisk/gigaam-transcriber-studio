<script setup lang="ts">
import { computed } from "vue";
import { useAppStore } from "./stores/app";
import { useRecordingStore } from "./stores/recording";
import { languageName } from "./lib/languages";

const app = useAppStore();
const recording = useRecordingStore();
const labels: Record<string, string> = { auto: "Авто", cpu: "CPU", directml: "DirectML", cuda: "CUDA", vulkan: "Vulkan" };
const choices = computed(() => app.asrModels.filter(m =>
  m.decoder !== "tinyasr" || m.downloaded || m.id === "tinyasr-en-ru-uk" || m.id === app.selectedModelId));
const languages = computed(() => (app.activeModel?.languages || [])
  .map(code => ({ code, name: languageName(code) }))
  .sort((a, b) => a.name.localeCompare(b.name, "ru")));
</script>

<template>
  <div class="picker">
    <select class="select" aria-label="Модель распознавания" v-model="app.selectedModelId" :disabled="recording.busy">
      <option v-for="m in choices" :key="m.id" :value="m.id">
        {{ m.name }} {{ m.downloaded ? "✓" : "(не скачана)" }}
      </option>
    </select>
    <span v-if="app.activeModel?.decoder === 'tinyasr'" class="hint" title="TinyASR использует процессор">CPU · INT4</span>
    <select v-else class="select" aria-label="Ускорение" v-model="app.selectedDevice" :disabled="recording.busy">
      <option v-for="d in app.devices" :key="d" :value="d">{{ labels[d] }}</option>
    </select>
    <select v-if="app.languageHint" class="select" aria-label="Язык записи"
      :value="app.recognition.language" :disabled="recording.busy"
      @change="app.language = ($event.target as HTMLSelectElement).value">
      <option v-if="app.activeModel?.family !== 'Canary'" value="">Определить язык</option>
      <option v-for="l in languages" :key="l.code" :value="l.code">{{ l.name }}</option>
    </select>
    <label v-if="app.canTranslate"><input type="checkbox" v-model="app.translate" :disabled="recording.busy"> Перевести на английский</label>
  </div>
</template>

<style scoped>
.picker { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
select { max-width: 290px; min-width: 94px; }
label { font-size: 13px; color: var(--text-1); }
</style>
