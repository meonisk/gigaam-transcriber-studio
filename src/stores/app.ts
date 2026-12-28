import { defineStore } from "pinia";
import { ref, computed, watch } from "vue";
import { api } from "../lib/tauri";
import { storeFolder, loadFolder } from "../lib/portable";
import type {
  ActiveTab,
  AudioDeviceInfo,
  GpuInfo,
  ModelSpec,
  SavedTranscript,
  StorageInfo,
  ToastItem,
  TranscribeJob,
  TranscriptSegment,
} from "../types";

export const ALL_FORMATS = ["txt", "srt", "json", "docx"] as const;

export const useAppStore = defineStore("app", () => {
  const activeTab = ref<ActiveTab>("transcribe");
  const theme = ref<"dark" | "light">(
    (localStorage.getItem("gigaam-theme") as "dark" | "light") || "dark"
  );

  const gpu = ref<GpuInfo>({
    available: false,
    name: "Проверка GPU...",
    vramUsedMb: 0,
    vramTotalMb: 0,
    utilizationPct: 0,
    temperatureC: 0,
    driverVersion: "",
    providers: ["auto", "cpu"],
  });

  const storage = ref<StorageInfo>({
    dataDir: "",
    modelsDir: "",
    portable: false,
    totalSizeMb: 0,
    loadedModelId: null,
    loadedProvider: null,
  });

  // Export / Auto-save preferences (persisted in localStorage)
  const autoSave = ref<boolean>(localStorage.getItem("gigaam-autosave") !== "false");
  const exportFormats = ref<string[]>(
    JSON.parse(localStorage.getItem("gigaam-formats") || '["txt","srt"]')
  );
  const outputDir = ref("");

  const models = ref<ModelSpec[]>([]);
  const selectedModelId = ref(localStorage.getItem("gigaam-model") || "gigaam-v4-e2e-rnnt");
  const selectedDevice = ref(localStorage.getItem("gigaam-device") || "auto");
  const language = ref(localStorage.getItem("gigaam-language") || "");
  const translate = ref(localStorage.getItem("gigaam-translate") === "true");
  const downloadProgress = ref<Record<string, { percent: number; filename: string }>>({});

  const jobs = ref<TranscribeJob[]>([]);
  const library = ref<SavedTranscript[]>([]);
  const audioDevices = ref<AudioDeviceInfo[]>([]);
  // Editor state with explicit save tracking
  const editorId = ref<string | null>(null);
  const editorTitle = ref<string>("Новый транскрипт");
  const editorAudioPath = ref<string | null>(null);
  const editorModelId = ref<string>("");
  const editorDurationSec = ref<number>(0);
  const editorSegments = ref<TranscriptSegment[]>([]);
  const editorDirty = ref<boolean>(false);
  const editorLastSavedAt = ref<string | null>(null);
  const editorSavedFormats = ref<string[]>([]);
  const editorSavedDir = ref<string | null>(null);

  // Toasts
  const toasts = ref<ToastItem[]>([]);

  const asrModels = computed(() => models.value.filter((m) => m.decoder !== "vad"));
  const activeModel = computed(() => models.value.find((m) => m.id === selectedModelId.value));
  const canTranslate = computed(() => ["canary-1b-v2", "whisper-large-v3", "whisper-small", "whisper-tiny"].includes(selectedModelId.value));
  const languageHint = computed(() => activeModel.value?.decoder === "tinyasr"
    ? activeModel.value.languages.length > 1
    : ["Whisper", "Canary", "Qwen"].includes(activeModel.value?.family || ""));
  const recognition = computed(() => ({
    language: languageHint.value && activeModel.value?.languages.includes(language.value)
      ? language.value : activeModel.value?.family === "Canary" ? "ru" : "",
    translate: canTranslate.value && translate.value,
  }));
  const devices = computed(() => activeModel.value?.decoder === "tinyasr" ? ["auto", "cpu"] : gpu.value.providers.filter(d =>
    d === "auto" || d === "cpu" || (activeModel.value?.decoder === "gguf" ? d === "vulkan" : d !== "vulkan")
  ));
  watch(selectedModelId, id => {
    localStorage.setItem("gigaam-model", id);
    if (!devices.value.includes(selectedDevice.value)) selectedDevice.value = "auto";
    if (!activeModel.value?.languages.includes(language.value)) language.value = "";
    translate.value = false;
  });
  watch(selectedDevice, value => localStorage.setItem("gigaam-device", value));
  watch(language, value => localStorage.setItem("gigaam-language", value));
  watch(translate, value => localStorage.setItem("gigaam-translate", String(value)));
  const pendingCount = computed(
    () => jobs.value.filter((j) => j.status === "queued" || j.status === "running").length
  );
  const unsavedJobsCount = computed(
    () =>
      jobs.value.filter(
        (j) => (j.status === "done" || j.status === "cancelled") && j.segments.length > 0 && j.savedFormats.length === 0
      ).length
  );

  let initialized = false;

  function applyTheme(t: "dark" | "light") {
    theme.value = t;
    document.documentElement.setAttribute("data-theme", t);
    localStorage.setItem("gigaam-theme", t);
  }

  function toggleTheme() {
    applyTheme(theme.value === "dark" ? "light" : "dark");
  }

  function setAutoSave(v: boolean) {
    autoSave.value = v;
    localStorage.setItem("gigaam-autosave", String(v));
  }

  function toggleFormat(fmt: string) {
    if (exportFormats.value.includes(fmt)) {
      if (exportFormats.value.length > 1) {
        exportFormats.value = exportFormats.value.filter((f) => f !== fmt);
      }
    } else {
      exportFormats.value = [...exportFormats.value, fmt];
    }
    localStorage.setItem("gigaam-formats", JSON.stringify(exportFormats.value));
  }

  async function chooseOutputDir() {
    const dir = await api.pickFolder();
    if (dir) {
      outputDir.value = dir;
      localStorage.setItem("gigaam-outdir", storeFolder(dir, storage.value.portable ? storage.value.dataDir : ""));
      notify(`Папка сохранения: ${dir}`, "success");
    }
  }

  function notify(text: string, kind: ToastItem["kind"] = "info") {
    const id = crypto.randomUUID();
    toasts.value.push({ id, text, kind });
    setTimeout(() => {
      toasts.value = toasts.value.filter((t) => t.id !== id);
    }, 3400);
  }

  async function init() {
    if (initialized) return;
    initialized = true;
    applyTheme(theme.value);

    await Promise.all([
      refreshGpu(),
      refreshModels(),
      refreshStorage(),
      refreshLibrary(),
      refreshAudioDevices(),
    ]);

    outputDir.value = loadFolder(localStorage.getItem("gigaam-outdir") || "", storage.value.portable ? storage.value.dataDir : "");
    if (!outputDir.value) {
      try {
        outputDir.value = await api.getDefaultOutputDir();
      } catch {
        // ignore
      }
    }

    const downloadedAsr = asrModels.value.find((m) => m.downloaded);
    if (downloadedAsr && !activeModel.value?.downloaded) {
      selectedModelId.value = downloadedAsr.id;
    }

    if (!devices.value.includes(selectedDevice.value)) selectedDevice.value = "auto";
    await api.onDownloadProgress((ev) => {
      if (ev.done) {
        delete downloadProgress.value[ev.modelId];
        refreshModels();
        refreshStorage();
        notify("Модель скачана и готова к работе", "success");
      } else {
        downloadProgress.value[ev.modelId] = {
          percent: ev.percent,
          filename: ev.filename,
        };
      }
    });

    await api.onTranscribeProgress((ev) => {
      const job = jobs.value.find((j) => j.id === ev.jobId);
      if (job) {
        job.stage = ev.stage;
        job.percent = ev.percent;
        if (ev.provider) job.provider = ev.provider;
        if (ev.rtf > 0) job.rtf = ev.rtf;
        job.etaSec = ev.etaSec;
      }
    });

    await api.onTranscribeSegment((ev) => {
      const job = jobs.value.find((j) => j.id === ev.jobId);
      if (job) {
        job.segments.push(ev.segment);
      }
    });

    setInterval(refreshGpu, 2500);
  }

  async function refreshGpu() {
    try {
      gpu.value = await api.getGpuInfo();
    } catch {
      // ignore
    }
  }

  async function refreshModels() {
    try {
      models.value = await api.getModels();
    } catch {
      // ignore
    }
  }

  async function refreshStorage() {
    try {
      storage.value = await api.getStorageInfo();
    } catch {
      // ignore
    }
  }

  async function refreshLibrary() {
    try {
      library.value = await api.listLibrary();
    } catch {
      // ignore
    }
  }

  async function unloadModel() {
    try { await api.unloadModel(); } catch (e) { notify(String(e), "error"); return; }
    await refreshStorage();
    notify("Модель выгружена из памяти (VRAM/RAM освобождена)", "info");
  }

  async function openModelsDir() {
    try {
      await api.openModelsDir();
    } catch (e) {
      notify(String(e), "error");
    }
  }

  async function openOutputDir(custom?: string | null) {
    const target = custom || outputDir.value;
    if (!target) return;
    try {
      await api.openFolder(target);
    } catch (e) {
      notify(String(e), "error");
    }
  }

  async function refreshAudioDevices() {
    try {
      audioDevices.value = await api.getAudioDevices();
    } catch {
      // ignore
    }
  }

  function addFiles(paths: string[]) {
    for (const p of paths) {
      const fileName = p.split(/[\\/]/).pop() || p;
      jobs.value.unshift({
        id: crypto.randomUUID(),
        filePath: p,
        fileName,
        modelId: selectedModelId.value,
        device: selectedDevice.value,
        status: "queued",
        stage: "В очереди",
        percent: 0,
        savedFormats: [],
        segments: [],
      });
    }
  }

  async function cancelActiveJob() {
    await api.cancelTranscribe();
    notify("Остановка транскрипции...", "info");
  }

  async function saveJobOutputs(job: TranscribeJob) {
    if (job.segments.length === 0) return;
    const formats = exportFormats.value.length > 0 ? exportFormats.value : ["txt"];
    const res = await api.exportMulti(job.fileName, job.segments, formats, outputDir.value);
    job.savedFormats = [...formats];
    job.savedDir = res.outputDir;

    const libId = job.libraryId || crypto.randomUUID();
    job.libraryId = libId;
    await api.saveLibraryTranscript({
      id: libId,
      title: job.fileName,
      audioPath: job.filePath,
      modelId: job.modelId,
      durationSec: job.durationSec || 0,
      createdAt: "",
      updatedAt: "",
      exportedFormats: [...formats],
      exportedDir: res.outputDir,
      segments: job.segments,
    });
    await refreshLibrary();
  }

  async function saveAllCompletedJobs() {
    const ready = jobs.value.filter(
      (j) => (j.status === "done" || j.status === "cancelled") && j.segments.length > 0
    );
    if (ready.length === 0) return;
    for (const job of ready) {
      await saveJobOutputs(job);
    }
    notify(
      `Сохранено файлов: ${ready.length} (${exportFormats.value.map((f) => f.toUpperCase()).join(", ")})`,
      "success"
    );
  }

  async function runQueue() {
    const queued = jobs.value.filter((j) => j.status === "queued");
    for (const job of queued) {
      job.status = "running";
      job.stage = "Запуск...";
      job.segments = [];
      job.savedFormats = [];
      job.error = undefined;
      job.modelId = selectedModelId.value;
      job.device = selectedDevice.value;
      try {
        const res = await api.transcribeFile({
          jobId: job.id,
          filePath: job.filePath,
          modelId: job.modelId,
          device: job.device,
          recognition: recognition.value,
        });
        job.status = res.cancelled ? "cancelled" : "done";
        job.stage = res.cancelled ? "Остановлено пользователем" : "Готово";
        job.percent = res.cancelled ? job.percent : 100;
        job.provider = res.provider;
        job.durationSec = res.durationSec;
        job.elapsedSec = res.elapsedSec;
        job.rtf = res.rtf;
        job.etaSec = 0;
        job.segments = res.segments;
        await refreshStorage();

        if (res.segments.length > 0) {
          if (autoSave.value) {
            await saveJobOutputs(job);
            notify(
              `Готово и сохранено: ${job.fileName} (${exportFormats.value.map((f) => f.toUpperCase()).join(", ")})`,
              "success"
            );
          } else {
            // Still save to internal library so nothing is ever lost
            const libId = job.libraryId || crypto.randomUUID();
            job.libraryId = libId;
            await api.saveLibraryTranscript({
              id: libId,
              title: job.fileName,
              audioPath: job.filePath,
              modelId: job.modelId,
              durationSec: job.durationSec || 0,
              createdAt: "",
              updatedAt: "",
              exportedFormats: [],
              exportedDir: null,
              segments: job.segments,
            });
            await refreshLibrary();
            notify(`Готово: ${job.fileName} (не экспортировано)`, "info");
          }
        }
      } catch (e: unknown) {
        job.status = "error";
        job.error = String(e);
        job.stage = "Ошибка";
        notify(String(e), "error");
      }
    }
  }

  async function copyTranscript(segments: TranscriptSegment[]) {
    const text = segments.map((s) => s.text.trim()).filter(Boolean).join("\n");
    if (!text) return;
    await api.deliver(text);
    notify("Текст скопирован в буфер обмена", "success");
  }

  function openInEditor(
    title: string,
    segments: TranscriptSegment[],
    audioPath: string | null = null,
    meta?: {
      id?: string;
      modelId?: string;
      durationSec?: number;
      savedFormats?: string[];
      savedDir?: string | null;
    }
  ) {
    editorId.value = meta?.id || crypto.randomUUID();
    editorTitle.value = title;
    editorAudioPath.value = audioPath;
    editorModelId.value = meta?.modelId || selectedModelId.value;
    editorDurationSec.value = meta?.durationSec || 0;
    editorSegments.value = segments.map((s) => ({ ...s }));
    editorSavedFormats.value = meta?.savedFormats ? [...meta.savedFormats] : [];
    editorSavedDir.value = meta?.savedDir || null;
    editorDirty.value = editorSavedFormats.value.length === 0;
    editorLastSavedAt.value =
      editorSavedFormats.value.length > 0 ? new Date().toLocaleTimeString() : null;
    activeTab.value = "editor";
  }

  function markEditorDirty() {
    editorDirty.value = true;
  }

  async function saveEditorNow() {
    if (editorSegments.value.length === 0) return;
    const formats = exportFormats.value.length > 0 ? exportFormats.value : ["txt"];
    const res = await api.exportMulti(
      editorTitle.value,
      editorSegments.value,
      formats,
      outputDir.value
    );
    const id = editorId.value || crypto.randomUUID();
    editorId.value = id;
    await api.saveLibraryTranscript({
      id,
      title: editorTitle.value,
      audioPath: editorAudioPath.value,
      modelId: editorModelId.value || selectedModelId.value,
      durationSec: editorDurationSec.value,
      createdAt: "",
      updatedAt: "",
      exportedFormats: [...formats],
      exportedDir: res.outputDir,
      segments: editorSegments.value,
    });
    editorDirty.value = false;
    editorLastSavedAt.value = new Date().toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    editorSavedFormats.value = [...formats];
    editorSavedDir.value = res.outputDir;
    await refreshLibrary();
    notify(
      `Сохранено: ${formats.map((f) => f.toUpperCase()).join(", ")}`,
      "success"
    );
  }

  async function deleteLibraryItem(id: string) {
    await api.deleteLibraryTranscript(id);
    await refreshLibrary();
    notify("Удалено из библиотеки", "info");
  }

  return {
    activeTab,
    theme,
    gpu,
    storage,
    autoSave,
    exportFormats,
    outputDir,
    models,
    asrModels,
    activeModel,
    pendingCount,
    unsavedJobsCount,
    selectedModelId,
    selectedDevice,
    downloadProgress,
    jobs,
    library,
    audioDevices,
    language,
    translate,
    devices,
    languageHint,
    canTranslate,
    recognition,
    editorId,
    editorTitle,
    editorAudioPath,
    editorSegments,
    editorDirty,
    editorLastSavedAt,
    editorSavedFormats,
    editorSavedDir,
    toasts,
    toggleTheme,
    setAutoSave,
    toggleFormat,
    chooseOutputDir,
    notify,
    init,
    refreshGpu,
    refreshModels,
    refreshStorage,
    refreshLibrary,
    unloadModel,
    openModelsDir,
    openOutputDir,
    refreshAudioDevices,
    addFiles,
    cancelActiveJob,
    saveJobOutputs,
    saveAllCompletedJobs,
    runQueue,
    copyTranscript,
    openInEditor,
    markEditorDirty,
    saveEditorNow,
    deleteLibraryItem,
  };
});
