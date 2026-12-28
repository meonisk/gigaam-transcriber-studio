import { computed, reactive, ref, watch } from "vue";
import { emitTo } from "@tauri-apps/api/event";
import { defineStore } from "pinia";
import { useAppStore } from "./app";
import { api } from "../lib/tauri";
import { correctTerms, stopOnRelease, type Mode } from "../lib/dictation";
import type { Finished, SavedTranscript, TranscriptSegment } from "../types";

export const useRecordingStore = defineStore("recording", () => {
  const app = useAppStore();
  const settings = reactive({
    input: "", microphone: "", silenceMs: 550, threshold: 0.008, drafts: true,
    saveAudio: false, history: true, shortcut: "Ctrl+Shift+Space", enabled: true,
    mode: "auto" as Mode, paste: true, oneLine: true, restore: false, overlay: "bottom",
    background: true, sound: false, dictionary: "", process: false,
    port: 11434, model: "", prompt: "Убери повторы и слова-паразиты. Сохрани смысл и язык. Верни только исправленный текст.",
  });
  try { Object.assign(settings, JSON.parse(localStorage.getItem("gigaam-recording") || "{}")); }
  catch { localStorage.removeItem("gigaam-recording"); }
  watch(settings, value => localStorage.setItem("gigaam-recording", JSON.stringify(value)));

  const phase = ref<"idle" | "starting" | "listening" | "paused" | "finishing">("idle");
  const active = computed(() => phase.value !== "idle");
  const dictation = ref(false);
  const elapsed = ref(0);
  const rms = ref(0);
  const speaking = ref(false);
  const provider = ref("");
  const draft = ref<TranscriptSegment | null>(null);
  const segments = ref<TranscriptSegment[]>([]);
  const last = ref<SavedTranscript | null>(null);
  const error = ref("");
  const shortcutError = ref("");
  const wayland = ref(false);
  const tray = ref(false);
  const autostart = ref(false);
  const microphones = computed(() => app.audioDevices.filter(d => d.kind === "input"));
  const busy = computed(() => active.value || app.jobs.some(j => j.status === "running"));
  const silero = computed(() => app.activeModel?.decoder === "tinyasr" || app.models.some(m => m.decoder === "vad" && m.downloaded));
  let id = "";
  let modelId = "";
  let pressedAt: number | null = null;
  let queuedAction = "";
  let process = false;
  let cancelled = false;
  let accepted = false;
  let audio: AudioContext | undefined;

  watch(() => [phase.value, rms.value, elapsed.value, draft.value, segments.value.length, error.value], () => {
    if (!dictation.value || settings.overlay === "off") return;
    void emitTo("indicator", "recording-state", {
      phase: phase.value, rms: rms.value, elapsed: elapsed.value, error: error.value, top: settings.overlay === "top",
      text: draft.value?.text || segments.value[segments.value.length - 1]?.text || "",
    });
  });
  function tone(start: boolean) {
    if (!settings.sound) return;
    try {
      audio ??= new AudioContext();
      void audio.resume();
      const oscillator = audio.createOscillator();
      const gain = audio.createGain();
      oscillator.frequency.value = start ? 740 : 480;
      gain.gain.value = 0.06;
      gain.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + 0.11);
      oscillator.connect(gain).connect(audio.destination);
      oscillator.start();
      oscillator.stop(audio.currentTime + 0.12);
    } catch { /* Audio feedback is optional. */ }
  }

  function report(e: unknown) {
    error.value = String(e);
    app.notify(error.value, "error");
  }

  function clear() {
    segments.value = [];
    draft.value = null;
    elapsed.value = 0;
    last.value = null;
    provider.value = "";
  }

  async function reset() {
    if (dictation.value && error.value && settings.overlay !== "off") {
      await new Promise(resolve => setTimeout(resolve, 2100));
    }
    await api.recordingStatus(false, dictation.value, "off").catch(report);
    id = "";
    phase.value = "idle";
    speaking.value = false;
    rms.value = 0;
    draft.value = null;
    await app.refreshStorage();
  }

  async function start(asDictation = false, format = settings.process) {
    if (busy.value) return;
    error.value = "";
    const device = asDictation ? settings.microphone : settings.input;
    const devices = asDictation ? microphones.value : app.audioDevices;
    if (!app.activeModel?.downloaded || !devices.some(d => d.id === device)) {
      if (asDictation) {
        app.activeTab = app.activeModel?.downloaded ? "dictation" : "models";
        await api.showMain();
      }
      return report(app.activeModel?.downloaded ? "Выберите доступный источник звука." : "Скачайте модель в разделе «Модели и GPU».");
    }
    dictation.value = asDictation;
    modelId = app.selectedModelId;
    process = asDictation && format;
    id = crypto.randomUUID();
    accepted = cancelled = false;
    queuedAction = "";
    phase.value = "starting";
    clear();
    try {
      await api.recordingStatus(true, asDictation, settings.overlay);
      await api.startLive(id, {
        modelId, device: app.selectedDevice, deviceId: device, recognition: app.recognition,
        silenceMs: settings.silenceMs, threshold: settings.threshold, drafts: settings.drafts,
        saveAudio: settings.saveAudio && (!asDictation || settings.history), dictation: asDictation,
      });
      accepted = true;
      if (queuedAction) await api.controlLive(id, queuedAction);
    } catch (e) {
      report(e);
      await reset();
    }
  }

  async function control(action: "stop" | "cancel" | "pause" | "resume") {
    if (!active.value || (phase.value === "finishing" && action !== "cancel")) return;
    if (action === "cancel") cancelled = true;
    if (action === "resume" || action === "pause") {
      phase.value = action === "pause" ? "paused" : "listening";
      rms.value = 0;
      speaking.value = false;
    } else {
      phase.value = "finishing";
      tone(false);
    }
    if (!accepted) { queuedAction = action; return; }
    try { await api.controlLive(id, action); } catch (e) { report(e); }
  }

  async function finish([key, aborted, result]: Finished) {
    if (key !== id) return;
    phase.value = "finishing";
    draft.value = null;
    try {
      if (aborted || cancelled) { clear(); return; }
      if ("Err" in result) return report(result.Err);
      const { audioPath, durationSec, error: failure } = result.Ok;
      elapsed.value = durationSec;
      segments.value = result.Ok.segments;
      if (failure) report(failure);
      if (!segments.value.length && !audioPath) {
        if (!failure) app.notify("Речь не обнаружена");
        return;
      }
      if (dictation.value) {
        segments.value = segments.value.map(s => ({ ...s, text: correctTerms(s.text, settings.dictionary) }));
      }
      let text = segments.value.map(s => s.text).join(" ").trim();
      if (process && text && !failure && settings.model.trim()) {
        try {
          text = await api.format(text, settings.port, settings.model.trim(), settings.prompt);
          segments.value = [{ ...segments.value[0], end: durationSec, text }];
        } catch { app.notify("Локальная обработка недоступна. Оставлен исходный текст.", "error"); }
      }
      if (cancelled) { clear(); return; }
      const now = new Date();
      const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
      const title = (dictation.value ? "Диктовка " : "Live ") +
        local.toISOString().slice(0, 19).replace("T", " ").replaceAll(":", "-") + " " + id.slice(0, 6);
      const item: SavedTranscript = { id, title, modelId, audioPath, durationSec,
        segments: segments.value, createdAt: "", updatedAt: "", exportedFormats: [], exportedDir: null };
      if (!dictation.value || settings.history) {
        try {
          last.value = await api.saveLibraryTranscript(item);
          if (!dictation.value && app.autoSave && text) {
            const saved = await api.exportMulti(title, item.segments, app.exportFormats, app.outputDir);
            last.value = await api.saveLibraryTranscript({ ...last.value, exportedFormats: [...app.exportFormats], exportedDir: saved.outputDir });
          }
        } catch (e) { report(e); }
        await app.refreshLibrary();
      }
      if (dictation.value && text && !failure && !cancelled) {
        const output = settings.paste && settings.oneLine ? text.replace(/[\t\r\n]+/g, " ") : text;
        await api.deliver(output, settings.paste, settings.restore);
        app.notify(settings.paste ? "Текст вставлен" : "Текст скопирован", "success");
      }
    } catch (e) { report(e); }
    finally {
      if ((aborted || cancelled) && "Ok" in result && result.Ok.audioPath && !last.value) {
        await api.discardRecording(key).catch(report);
      }
      await reset();
    }
  }

  function action(cmd: string) {
    if (cmd === "close") {
      app.activeTab = "live";
      app.notify("Сначала завершите запись.");
      return;
    }
    if (cmd === "release") {
      const down = pressedAt;
      pressedAt = null;
      if (down !== null && dictation.value && stopOnRelease(settings.mode, performance.now() - down)) void control("stop");
      return;
    }
    if (active.value && !dictation.value) return;
    if (cmd === "cancel") { void control("cancel"); return; }
    if (cmd === "press") {
      if (pressedAt !== null || !settings.enabled) return;
      pressedAt = performance.now();
    }
    if (active.value) {
      if (cmd !== "press" || settings.mode !== "hold") void control("stop");
    } else {
      void start(true, cmd === "process" || settings.process);
    }
  }

  async function applyShortcut() {
    shortcutError.value = "";
    try {
      await api.setShortcut(settings.enabled ? settings.shortcut : "", settings.background);
    } catch (e) { shortcutError.value = String(e); }
  }

  async function init() {
    if (!settings.input) settings.input = microphones.value[0]?.id || app.audioDevices[0]?.id || "";
    if (!settings.microphone) settings.microphone = microphones.value[0]?.id || "";
    await api.onUpdate(([key, event]) => {
      if (key !== id || cancelled) return;
      switch (event.type) {
        case "ready":
          if (phase.value === "starting") { phase.value = "listening"; tone(true); }
          break;
        case "provider": provider.value = event.name; break;
        case "level":
          if (phase.value !== "paused") { rms.value = event.rms; speaking.value = event.speaking; }
          elapsed.value = event.elapsed;
          break;
        case "text":
          draft.value = event.draft ? event.segment : null;
          if (!event.draft && event.segment.text) segments.value.push(event.segment);
      }
    });
    await api.onFinished(finish);
    await api.onAction(action);
    const [command, launch, hasTray, wl] = await api.desktopInit();
    autostart.value = launch;
    wayland.value = wl;
    tray.value = hasTray;
    if (wl && !localStorage.getItem("gigaam-overlay-set")) settings.overlay = "off";
    await applyShortcut();
    if (command) action(command);
  }

  function edit() {
    const item = last.value;
    app.openInEditor(item?.title || "Диктовка", segments.value, item?.audioPath, {
      id: item?.id, modelId, durationSec: elapsed.value, savedFormats: item?.exportedFormats, savedDir: item?.exportedDir,
    });
  }

  return { settings, phase, active, dictation, busy, elapsed, rms, speaking, provider, draft, segments,
    last, error, shortcutError, wayland, tray, autostart, microphones, silero, init, applyShortcut, start, control, edit, clear };
});
