<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { AudioLines, Radio, Square, RefreshCw, Edit3, Trash2, Volume2, Pause, Play, Copy, ArrowDown, SlidersHorizontal, Check, X } from "lucide-vue-next";
import { useAppStore } from "../stores/app";
import { useRecordingStore } from "../stores/recording";
import ModelPicker from "../ModelPicker.vue";

const app = useAppStore();
const rec = useRecordingStore();
const prefs = rec.settings;
const feed = ref<HTMLElement>();
const follow = ref(true);
const status = computed(() => ({
  idle: "Готово к записи", starting: "Открываю устройство…", paused: "Пауза",
  listening: !rec.provider ? "Запись идёт, загружаю модель…" : rec.speaking ? "Речь" : "Слушаю", finishing: "Завершаю распознавание…",
}[rec.phase]));
const input = computed({
  get: () => rec.dictation && rec.active ? prefs.microphone : prefs.input,
  set: (value: string) => { prefs.input = value; },
});

function fmt(sec: number) {
  const part = (n: number) => String(Math.floor(n)).padStart(2, "0");
  return (sec >= 3600 ? part(sec / 3600) + ":" : "") + part((sec / 60) % 60) + ":" + part(sec % 60);
}

function scrollEnd() {
  follow.value = true;
  if (feed.value) feed.value.scrollTop = feed.value.scrollHeight;
}
function onScroll() {
  const el = feed.value;
  if (el) follow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
}
watch(() => [rec.segments.length, rec.draft], async () => {
  if (follow.value) { await nextTick(); scrollEnd(); }
}, { immediate: true });
</script>

<template>
  <div class="live">
    <header class="line">
      <div>
        <h1>{{ rec.active && rec.dictation ? "Диктовка" : "Live-транскрипция" }}</h1>
        <p>Фраза уточняется во время речи. После паузы текст закрепляется.</p>
      </div>
      <button class="btn btn-sm" @click="app.activeTab = 'dictation'">Диктовка в другие приложения</button>
    </header>
    <section class="card controls">
      <ModelPicker />
      <div class="line">
        <select class="select input-device" v-model="input" aria-label="Источник звука" :disabled="rec.active">
          <option v-if="!app.audioDevices.some(d => d.id === input)" :value="input" disabled>Устройство недоступно</option>
          <option v-for="d in app.audioDevices" :key="d.id" :value="d.id">{{ d.name }}</option>
        </select>
        <button class="btn" aria-label="Обновить список устройств" :disabled="rec.active" @click="app.refreshAudioDevices()">
          <RefreshCw :size="16" />
        </button>
      </div>
      <details>
        <summary><SlidersHorizontal :size="15" /> {{ app.activeModel?.decoder === "tinyasr" ? "TinyASR · паузы автоматически" : (rec.silero ? "Silero VAD" : "По громкости") + " · пауза " + prefs.silenceMs + " мс" }} · {{ prefs.saveAudio ? "текст и WAV" : "только текст" }}</summary>
        <fieldset :disabled="rec.active">
          <label v-if="app.activeModel?.decoder !== 'tinyasr'">Пауза <input type="range" min="200" max="1800" step="50" v-model.number="prefs.silenceMs"></label>
          <label v-if="!rec.silero">Порог {{ prefs.threshold }} <input type="range" min="0.001" max="0.05" step="0.001" v-model.number="prefs.threshold"></label>
          <label><input type="checkbox" v-model="prefs.drafts"> Показывать черновики</label>
          <label><input type="checkbox" v-model="prefs.saveAudio"> Сохранять звук в библиотеке</label>
        </fieldset>
      </details>
      <div v-if="!app.activeModel?.downloaded" class="line notice">
        Сначала скачайте модель распознавания.
        <button class="btn btn-sm" @click="app.activeTab = 'models'">Открыть модели</button>
      </div>
      <div class="line transport">
        <button class="btn btn-primary" v-if="!rec.active" @click="rec.start()"
          :disabled="rec.busy || !app.activeModel?.downloaded || !app.audioDevices.some(d => d.id === input)">
          <Radio :size="16" /> Начать запись
        </button>
        <template v-else>
          <button class="btn btn-danger" :disabled="rec.phase === 'finishing'" @click="rec.control('stop')">
            <Square :size="14" /> Завершить
          </button>
          <button v-if="!rec.dictation && ['listening', 'paused'].includes(rec.phase)" class="btn"
            @click="rec.control(rec.phase === 'paused' ? 'resume' : 'pause')">
            <Play v-if="rec.phase === 'paused'" :size="15"/><Pause v-else :size="15"/>
            {{ rec.phase === "paused" ? "Продолжить" : "Пауза" }}
          </button>
          <button v-if="rec.dictation" class="btn" @click="rec.control('cancel')"><X :size="15"/>Отмена</button>
        </template>
        <time>{{ fmt(rec.elapsed) }}</time>
        <Volume2 :size="15" />
        <div class="meter" role="meter" aria-label="Громкость" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="Math.round(rec.rms * 100)">
          <div :style="{ transform: 'scaleX(' + rec.rms + ')' }" :class="{ speech: rec.speaking }"></div>
        </div>
        <span>{{ status }}</span>
      </div>
      <p role="alert" v-if="rec.error" class="error">{{ rec.error }}</p>
    </section>
    <section class="card result">
      <header class="line">
        <strong>Расшифровка</strong>
        <span v-if="rec.provider" class="badge">{{ rec.provider }}</span>
        <span v-if="rec.last" class="saved"><Check :size="14"/> В библиотеке</span>
        <div class="line actions" v-if="rec.segments.length">
          <button class="btn btn-sm" @click="app.copyTranscript(rec.segments)"><Copy :size="14"/> Копировать</button>
          <button class="btn btn-sm" :disabled="rec.active" @click="rec.edit"><Edit3 :size="14"/> Редактор</button>
          <button aria-label="Очистить экран" title="Очистить экран" class="btn btn-sm" :disabled="rec.active" @click="rec.clear"><Trash2 :size="14"/></button>
        </div>
      </header>
      <div class="feed" ref="feed" @scroll="onScroll" role="log">
        <div class="empty" v-if="!rec.segments.length && !rec.draft">
          <AudioLines :size="32" />
          <span>{{ rec.active ? (rec.phase === "paused" ? "Запись приостановлена" : "Жду первую фразу…") : "Выберите микрофон или системный звук и начните запись." }}</span>
        </div>
        <div class="segment" v-for="s in rec.segments" :key="s.id"><time>{{ fmt(s.start) }}</time>{{ s.text }}</div>
        <div class="segment draft" v-if="rec.draft?.text"><time>{{ fmt(rec.draft.start) }}</time>{{ rec.draft.text }}</div>
      </div>
      <button class="btn btn-sm bottom" v-if="!follow" @click="scrollEnd"><ArrowDown :size="14"/> К последней фразе</button>
    </section>
  </div>
</template>

<style scoped>
.live, .controls, .result { display: flex; flex-direction: column; gap: 14px; }
.live { height: 100%; }
.line, summary, fieldset, label, .saved { display: flex; align-items: center; gap: 9px; }
header.line:first-child { flex-wrap: wrap; }
.live > header { justify-content: space-between; }
h1 { margin: 0; font-size: 23px; letter-spacing: -.025em; }
p { color: var(--text-1); margin: 3px 0 0; }
.input-device { flex: 1; min-width: 0; }
summary { color: var(--text-1); font-size: 12.5px; cursor: pointer; width: fit-content; }
summary:hover { color: var(--accent-text); }
fieldset { flex-wrap: wrap; margin: 12px 0 0; padding: 0; border: 0; gap: 16px; }
label { gap: 6px; font-size: 13px; }
.transport { padding-top: 14px; border-top: 1px solid var(--border); flex-wrap: wrap; color: var(--text-1); font-size: 13px; }
time { font-variant-numeric: tabular-nums; }
.transport time { font-weight: 600; font-size: 17px; color: var(--text-0); margin: 0 8px; }
.meter { height: 8px; background: var(--bg-3); overflow: hidden; border-radius: 3px; flex: 1; min-width: 56px; }
.meter > div { height: 100%; background: var(--accent); transform-origin: left; transition: transform 90ms linear; }
.meter > .speech { background: var(--green); }
.result { flex: 1; min-height: 220px; position: relative; }
.result header { padding-bottom: 12px; border-bottom: 1px solid var(--border); }
.actions { margin-left: auto; }
.feed { overflow-y: auto; flex: 1; }
.empty { display: grid; justify-items: center; align-content: center; gap: 12px; color: var(--text-1); min-height: 100%; }
.empty svg { color: var(--accent-text); }
.segment { display: flex; gap: 18px; padding: 9px 3px; line-height: 1.65; font-size: 15px; user-select: text; overflow-wrap: anywhere; }
.segment time { color: var(--text-1); font-size: 12px; padding-top: 3px; flex-shrink: 0; }
.saved { color: var(--green-text); font-size: 12px; gap: 4px; }
.draft { color: var(--accent-text); font-style: italic; }
.bottom { position: absolute; bottom: 10px; right: 32px; }
.error { color: var(--red-text); }
.notice { color: var(--amber-text); }
</style>
