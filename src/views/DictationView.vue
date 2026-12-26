<script setup lang="ts">
import { ref } from "vue";
import { Keyboard, Mic, Clipboard, RefreshCw, SlidersHorizontal, BookOpen } from "lucide-vue-next";
import { useAppStore } from "../stores/app";
import { useRecordingStore } from "../stores/recording";
import { api } from "../lib/tauri";
import ModelPicker from "../ModelPicker.vue";

const app = useAppStore();
const rec = useRecordingStore();
const prefs = rec.settings;
const key = ref(prefs.shortcut);
const cli = "gigaam-transcriber --toggle-transcription";
async function configure() {
  const previous = prefs.shortcut;
  prefs.shortcut = key.value.trim();
  await rec.applyShortcut();
  if (rec.shortcutError) prefs.shortcut = previous;
  else app.notify("Настройки диктовки сохранены", "success");
}
async function setLaunch(event: Event) {
  const input = event.target as HTMLInputElement;
  input.disabled = true;
  try {
    await api.setAutostart(input.checked);
    rec.autostart = input.checked;
  } catch (e) {
    input.checked = rec.autostart;
    app.notify(String(e), "error");
  } finally { input.disabled = false; }
}
function changedOverlay() {
  localStorage.setItem("gigaam-overlay-set", "1");
}
</script>

<template>
  <div class="dictation">
    <header>
      <h1>Диктовка</h1>
      <p>Поставьте курсор в поле ввода или выберите ячейку в таблице. Нажмите сочетание и говорите.</p>
    </header>
    <div v-if="rec.active" class="row">
      <span>{{ rec.phase === "finishing" ? "Завершаю распознавание…" : "Идёт запись" }}</span>
      <button class="btn btn-sm" @click="app.activeTab = 'live'">К записи</button>
    </div>
    <p v-if="rec.error" role="alert" class="error">{{ rec.error }}</p>
    <fieldset class="card" :disabled="rec.busy">
      <h2><Keyboard :size="18"/> Управление</h2>
      <template v-if="!rec.wayland">
        <div class="row">
          <label><input type="checkbox" v-model="prefs.enabled" @change="rec.applyShortcut"> Глобальные клавиши</label>
          <input class="input" v-model="key" aria-label="Горячая клавиша" :disabled="!prefs.enabled" @keydown.enter="configure">
          <button class="btn btn-sm" @click="configure" :disabled="!prefs.enabled || !key.trim()">Применить</button>
          <select class="select" v-model="prefs.mode" aria-label="Режим нажатия">
            <option value="auto">Нажатие или удержание</option>
            <option value="hold">Только удержание</option>
            <option value="toggle">Только нажатие</option>
          </select>
        </div>
        <p v-if="rec.shortcutError" role="alert" class="error">{{ rec.shortcutError }}</p>
        <p v-if="prefs.enabled">
          <template v-if="prefs.mode !== 'toggle'">Удерживайте клавиши, пока говорите. </template>
          <template v-if="prefs.mode !== 'hold'">Нажмите один раз для начала, ещё раз для завершения. </template>
          Для отмены нажмите Esc.
        </p>
      </template>
      <template v-else>
        <p>В Wayland назначьте в настройках клавиатуры две системные команды. Первая переключает запись, вторая отменяет её.</p>
        <code>{{ cli }}</code><code>gigaam-transcriber --cancel</code>
      </template>
      <div class="row">
        <label>Индикатор
          <select class="select" v-model="prefs.overlay" @change="changedOverlay">
            <option value="bottom">Внизу экрана</option>
            <option value="top">Вверху экрана</option>
            <option value="off">Скрыт</option>
          </select>
        </label>
        <label><input type="checkbox" v-model="prefs.sound"> Сигнал записи</label>
        <label v-if="rec.tray"><input type="checkbox" v-model="prefs.background" @change="rec.applyShortcut"> Сворачивать в трей при закрытии</label>
        <label v-if="rec.tray && !app.storage.portable"><input type="checkbox" :checked="rec.autostart" @change="setLaunch"> Запускать при входе</label>
      </div>
      <p v-if="rec.wayland">В некоторых окружениях Wayland индикатор перехватывает фокус. Если вставка не работает, скройте его.</p>
    </fieldset>
    <fieldset class="card" :disabled="rec.busy">
      <h2><Mic :size="18"/> Распознавание</h2>
      <div class="row">
        <select class="select mic" v-model="prefs.microphone" aria-label="Микрофон для диктовки">
          <option v-if="!rec.microphones.some(m => m.id === prefs.microphone)" :value="prefs.microphone" disabled>Выберите микрофон</option>
          <option v-for="mic in rec.microphones" :key="mic.id" :value="mic.id">{{ mic.name }}</option>
        </select>
        <button class="btn" aria-label="Обновить список" @click="app.refreshAudioDevices"><RefreshCw :size="15" /></button>
      </div>
      <ModelPicker />
      <button class="btn btn-sm" v-if="!app.activeModel?.downloaded" @click="app.activeTab = 'models'">Скачать модель</button>
      <p>Модель общая для файлов и записи. Диктовка всегда использует выбранный микрофон.</p>
    </fieldset>
    <fieldset class="card" :disabled="rec.active">
      <h2><Clipboard :size="18"/> Вставка и история</h2>
      <div class="row">
        <select class="select" v-model="prefs.paste" aria-label="Куда поместить текст">
          <option :value="true">Вставить в активное поле</option>
          <option :value="false">Только скопировать</option>
        </select>
        <label v-if="prefs.paste"><input type="checkbox" v-model="prefs.oneLine"> Одна строка для таблиц</label>
        <label v-if="prefs.paste"><input type="checkbox" v-model="prefs.restore"> Вернуть прежний текст в буфер</label>
      </div>
      <p v-if="rec.wayland">Для вставки нужен wtype. Сохраняйте фокус в нужном поле до окончания обработки.</p>
      <p v-else>Если сменить окно, текст останется в буфере обмена. При восстановлении буфера сохраняется только обычный текст.</p>
      <div class="row">
        <label><input type="checkbox" v-model="prefs.history"> Сохранять диктовки в библиотеке</label>
        <label v-if="prefs.history"><input type="checkbox" v-model="prefs.saveAudio"> Сохранять звук для воспроизведения</label>
      </div>
    </fieldset>
    <fieldset class="card" :disabled="rec.active">
      <h2><BookOpen :size="18"/> Мой словарь</h2>
      <p>По одной замене на строку. Регистр исходной фразы не важен.</p>
      <textarea class="input" rows="3" placeholder="гига ам = GigaAM&#10;прайм ворлд = Prime World" aria-label="Словарь замен" v-model="prefs.dictionary"></textarea>
    </fieldset>
    <fieldset class="card" :disabled="rec.active">
      <h2><SlidersHorizontal :size="18"/> Обработка текста</h2>
      <label><input type="checkbox" v-model="prefs.process"> Исправлять текст с помощью локальной языковой модели</label>
      <template v-if="prefs.process">
        <p>Нужен запущенный на этом ПК сервер с API OpenAI. Он получит текст диктовки. При ошибке останется исходная расшифровка.</p>
        <div class="row">
          <label>Порт 127.0.0.1 <input class="input port" type="number" min="1" max="65535" v-model.number="prefs.port"></label>
          <input class="input" placeholder="Имя модели на сервере" aria-label="Языковая модель" v-model="prefs.model">
        </div>
        <p v-if="!prefs.model.trim()" class="error">Укажите имя модели, чтобы включить обработку.</p>
        <textarea class="input" rows="2" v-model="prefs.prompt" aria-label="Инструкция модели"></textarea>
      </template>
    </fieldset>
  </div>
</template>

<style scoped>
.dictation, fieldset { display: flex; flex-direction: column; gap: 14px; }
.dictation { padding-bottom: 22px; max-width: 1120px; }
fieldset { min-width: 0; margin: 0; gap: 12px; }
fieldset:disabled { opacity: .7; }
h1, h2, p { margin: 0; }
h1 { font-size: 23px; letter-spacing: -.025em; }
h2 { font-size: 15px; gap: 9px; }
h2 svg { color: var(--accent-text); }
p { color: var(--text-1); font-size: 13px; }
.row, h2, label { display: flex; align-items: center; flex-wrap: wrap; }
.row { gap: 12px 18px; }
label { gap: 7px; font-size: 13px; }
input[type=checkbox] { margin: 0; }
.mic { flex: 1; min-width: 0; }
.port { width: 96px; }
textarea { resize: vertical; }
.error { color: var(--red-text); }
code { user-select: all; color: var(--accent-text); }
</style>
