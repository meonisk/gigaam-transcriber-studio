# GigaAM Transcriber

Современный лаунчер на Python поверх [GigaAM](https://github.com/salute-developers/GigaAM)
для русскоязычной транскрипции с **умной нарезкой по паузам** (silero-vad)
и **ONNX-ускорением**, плюс **live-режимы для Windows** (захват аудио
конкретного процесса и/или окна с потоковой VAD-сегментацией и
инкрементальной транскрипцией в реальном времени).

Доступные интерфейсы:

- batch CLI (Typer), полноэкранный TUI (Textual), Web UI (Gradio);
- live CLI / live TUI / простой GUI (Tkinter);
- мульти-сессии: несколько окон / процессов параллельно с **одной общей моделью**.
- простой desktop-интерфейс для файлов с локальным определением говорящих.

## Быстрый запуск окна и сборка EXE

```powershell
python run_desktop.py
powershell -ExecutionPolicy Bypass -File scripts/build_exe.ps1
```

Готовое приложение появится в `dist/GigaAM Transcriber/GigaAM Transcriber.exe`.
Однофайловая версия появится в `dist/GigaAM Transcriber Portable.exe`.
Она работает в портативном режиме: рядом с EXE автоматически создаются
`Результаты`, `Модели` и `Временные файлы`; постоянные данные не раскладываются
по профилю Windows. Из главного окна доступны обработка файла и live-захват.
При первом распознавании оно скачает модели, затем работает локально. Метки
`Говорящий 1`, `Говорящий 2` сохраняются в TXT, JSON и SRT. В окне можно
оставить автоматическое определение количества голосов (`0`) или указать его
точно для более устойчивого результата.

---

## Установка

```bash
pip install -e .
# ffmpeg должен быть в PATH:
#   Ubuntu/Debian: sudo apt install ffmpeg
#   Windows:       winget install ffmpeg
```

После `pip install -e .` доступна точка входа `gigaam-cli`. Главное меню
запускается через `python main.py` — оно показывает стрелочный список
лаунчеров и работает без `pip install` (в `main.py` есть `sys.path`-bootstrap).

> **Live-режимы — Windows-only.** Зависимости `proc-tap`, `windows-capture`,
> `pycaw`, `pywin32`, `comtypes` ставятся только при `sys_platform == 'win32'`,
> на остальных ОС batch-часть продолжает работать.

## Быстрый старт

```bash
# Главное меню (стрелки ↑/↓ + Enter)
python main.py
```

Меню перечисляет 8 приложений; каждое можно запустить и напрямую через
свой `run_*.py`-launcher.

## Лаунчеры

| Скрипт | Назначение |
|---|---|
| `run_transcribe.py` | Batch-транскрипция файла или папки (CLI). |
| `run_tui.py` | Полноэкранный Textual TUI (batch). |
| `run_webui.py` | Gradio Web UI в браузере. |
| `run_models.py` | Каталог моделей GigaAM, описания, ONNX-экспорт. |
| `run_gui.py` | 🔴 Live: простое Tkinter-окно (Windows). |
| `run_live_audio.py` | 🔴 Live: захват аудио процесса (CLI, Windows). |
| `run_live_window.py` | 🔴 Live: захват окна — видео+аудио (CLI, Windows). |
| `run_live_tui.py` | 🔴 Live TUI на Textual со вкладками (Windows). |
| `run_live_audio_multi.py` | 🔴 Live multi: несколько процессов параллельно. |
| `run_live_window_multi.py` | 🔴 Live multi: несколько окон параллельно. |

Все лаунчеры понимают `--config` и читают/пишут единый `config.yaml`.

## Batch-транскрипция

```bash
# Полный пайплайн (конвертация → сегменты → текст → JSON/TXT/SRT)
python run_transcribe.py data/lecture.mp3

# Папка целиком (рекурсивно)
python run_transcribe.py ./folder --recursive

# Выбор модели + ускорение через ONNX
python run_transcribe.py data/lecture.mp3 --model v3_e2e_rnnt --backend onnx

# Только конвертация / только сегментация
python run_transcribe.py convert data/file.mp4 -o ./output
python run_transcribe.py segment converted/lecture.wav --target 25 --silence 300

# Удалить промежуточные segments/ и converted/
python run_transcribe.py cleanup
```

Без аргументов запустится **интерактивное меню со стрелками**: путь к файлу
с автодополнением по Tab, выбор модели — со встроенным описанием каждого
варианта и пометкой `✓ кэш` для уже скачанных весов.

## Web UI

```bash
python run_webui.py
# → http://localhost:7860
```

Drag-&-drop файла, выбор модели с подсказками, скачивание `.txt`/`.json`/`.srt`.

## TUI (полноэкранный, со вкладками)

```bash
python run_tui.py
```

Textual-приложение в терминале: вкладки Файл / Модель / Сегментация /
Производительность / Запуск, мышь, `Tab`-навигация.

- **Ctrl+R** — запустить пайплайн
- **Ctrl+S** — сохранить выбор в `config.yaml`
- **q** — выход

При выборе модели справа в реальном времени появляется её описание
(скорость, VRAM, нужен ли экспорт ONNX). Лог пайплайна стримится прямо
во вкладке «Запуск».

## 🔴 Live-режимы (Windows)

Захватывают аудио конкретного процесса (через WASAPI process-loopback
поверх `proc-tap`) и/или окно (через WindowsGraphicsCapture поверх
`windows-capture`). Аудио проходит через **silero-VAD** и нарезается
на сегменты «по тишине», сегменты транскрибируются в фоне, транскрипт
дописывается инкрементально.

```bash
# 1) Простое Tkinter-окно (рекомендуемый старт)
python run_gui.py

# 2) CLI с picker'ом процессов
python run_live_audio.py
python run_live_audio.py --pid 1234     # сразу по PID
python run_live_audio.py --list         # список и выйти

# 3) CLI: окно + системный звук этого окна
python run_live_window.py
python run_live_window.py --title "VLC"
python run_live_window.py --hwnd 123456
python run_live_window.py --list

# 4) Полноэкранный live-TUI
python run_live_tui.py
```

Что лежит в папке сессии (`data/live/<timestamp>_<label>/`):

- `session.wav` — оригинальный звук в нативном качестве (PCM_16/24/FLOAT);
- `segments/*.wav` — отдельные ASR-сегменты (по дефолту FLOAT, без потерь);
- `final.mp4` — для оконных сессий: видео + аудио, склеенные ffmpeg
  (libx264 / NVENC / QSV / AMF — выбирается автоматически);
- `transcript.{txt,json,srt}` — транскрипт, инкрементально пополняемый.

### Параллельные сессии (multi)

Запись нескольких источников одновременно с **одной загруженной моделью**
(GigaAM грузится один раз и шарится через `ThreadSafeTranscriber`-прокси
с сериализующим мьютексом):

```bash
# Несколько процессов: multi-select picker, либо --pid сразу
python run_live_audio_multi.py
python run_live_audio_multi.py --pid 1234 --pid 5678

# Несколько окон одновременно
python run_live_window_multi.py
python run_live_window_multi.py --hwnd 111 --hwnd 222
```

> ⚠ NVENC у потребительских GPU имеет лимит одновременных энкодинг-сессий
> (обычно 3–5). Если один из ffmpeg-процессов падает при multi-окне —
> переключите `live.video.encoder: libx264` в `config.yaml` (CPU-кодирование
> без лимитов).

### Конфиг live-режима (фрагмент `config.yaml`)

```yaml
live:
  audio:
    source: process              # process | loopback (fallback на default speakers)
    fallback_to_loopback: true   # авто-переход если proc-tap недоступен
    session_wav_subtype: PCM_16  # PCM_16 | PCM_24 | FLOAT
  segmenter:
    speech_threshold: 0.5
    min_silence_ms: 400
    target_segment_sec: 20.0     # копим до этой длины, режемся в первой паузе ПОСЛЕ
    long_silence_ms: 1500        # тишина дольше — закрываемся даже если короче target
    max_segment_sec: 25.0        # жёсткий потолок под GigaAM v3
    soft_max_ratio: 0.85         # с этой доли от max ищем «мягкий» срез
    pad_ms: 200
    wav_subtype: FLOAT           # квантование ASR-сегментов
  video:
    fps: 30
    crf: 26                      # 23 — visually-lossless, 26 — заметно меньше
    preset: medium
    max_height: 1080             # 0 = native
    fit_mode: contain            # contain (letterbox) | stretch | cover
    encoder: auto                # auto | libx264 | h264_nvenc | h264_qsv | h264_amf
    nvenc_preset: p4
    nvenc_cq: 23
    audio_bitrate: 256k
  output:
    sessions_dir: data/live
    save_session_wav: true
    save_segments_wav: true
    cleanup_segments_after: false
    incremental_save_every_segment: true
```

## Модели GigaAM

```bash
python run_models.py                    # таблица всех моделей
python run_models.py info v3_e2e_rnnt   # подробное описание
python run_models.py export v3_e2e_rnnt # экспорт в ONNX
```

| Версия | Когда выбирать |
|---|---|
| `v3_ctc` | Быстрый базовый ASR без пунктуации (для длинных лекций при дефиците VRAM). |
| `v3_rnnt` | Точнее CTC на разговорной речи, без пунктуации. |
| `v3_e2e_ctc` | CTC + встроенная пунктуация и нормализация чисел. |
| **`v3_e2e_rnnt`** | **По умолчанию**. Лучшее качество + пунктуация. |
| `v3_ssl` | Foundation-модель (эмбеддинги). **Не для транскрипции** — для дообучения и поиска. |

Веса автоматически скачиваются GigaAM в `~/.cache/gigaam/<version>.ckpt` при
первом обращении.

## ONNX-ускорение

```bash
python run_models.py export v3_e2e_rnnt   # ~30 сек, кладёт в ./models/onnx/v3_e2e_rnnt/
python run_transcribe.py lecture.mp3 --backend onnx
```

На GPU даёт 2-3× относительно PyTorch для CTC, 3-4× для RNN-T (`onnxruntime-gpu`).

> **Triton Inference Server / TensorRT** — официальные скрипты от GigaAM
> лежат в [`triton_scripts/`](https://github.com/salute-developers/GigaAM/tree/main/triton_scripts);
> их интеграция в этот проект не входит (нужен NVIDIA-стек).

## Docker

```bash
# CPU образ + Web UI
docker compose --profile cpu up

# GPU (требует nvidia-container-toolkit)
docker compose --profile gpu up

# Batch-режим CLI:
docker compose --profile cpu run --rm gigaam-cpu \
    transcribe /data/lecture.mp3 --out /output
```

Хостовый `~/.cache/gigaam` смонтирован внутрь контейнера — модели не
перекачиваются между запусками. Live-режимы в Docker **не работают**:
WASAPI / WindowsGraphicsCapture требуют нативный Windows-host.

## Конфигурация

Файл — `config.yaml` в корне проекта. Все ключи имеют разумные дефолты;
менять можно вручную, через TUI (`Ctrl+S` сохраняет выбор), либо через CLI
(подкоманды `config show / get / set` есть в `run_transcribe.py`).

## Структура

```
src/gigaam_transcriber/
├─ core/
│  ├─ pipeline.py        # UI-агностичный batch-пайплайн
│  ├─ transcriber.py     # обёртка GigaAM (PyTorch / ONNX) + ThreadSafe-прокси
│  ├─ converter.py       # ffmpeg → WAV (16k mono)
│  ├─ segmenter.py       # silero-vad умная нарезка (offline)
│  ├─ cache.py           # дисковый кэш сегментов
│  ├─ progress.py        # абстракция прогресса для CLI/TUI/WebUI
│  └─ onnx_fix.py        # фиксы экспорта/инференса ONNX
├─ live/                 # Windows-only, ленивые импорты
│  ├─ audio_capture.py     # WASAPI process-tap
│  ├─ window_capture.py    # WindowsGraphicsCapture
│  ├─ stream_segmenter.py  # потоковый VAD + нарезка по паузам
│  ├─ transcribe_worker.py # фоновый воркер транскрипции
│  ├─ wav_writer.py        # инкрементальная запись session.wav / segments
│  ├─ video_encoder.py     # ffmpeg pipe-encoder (libx264/NVENC/QSV/AMF)
│  ├─ muxer.py             # mux video+audio в final.mp4
│  ├─ session.py           # LiveSession (audio / window)
│  ├─ runner.py            # одиночная live-сессия + Rich-progress
│  ├─ multi_runner.py      # параллельный запуск нескольких сессий
│  ├─ audio_pipeline.py    # сборка стрим-пайплайна
│  ├─ pickers.py           # списки процессов/окон (pycaw/pywin32)
│  ├─ thread_priority.py   # повышение приоритета capture-потока
│  ├─ cli.py / tui.py      # внутренние реализации live-CLI / live-TUI
├─ ui/
│  ├─ cli.py             # batch CLI (Typer + Rich)
│  ├─ tui.py             # batch TUI (Textual)
│  ├─ webui.py           # Web UI (Gradio)
│  ├─ gui.py             # Tkinter live-GUI
│  ├─ pickers.py         # интерактивные batch-меню (questionary)
│  └─ _helpers.py        # console / load_cfg / preload_transcriber и т.п.
└─ config/
   ├─ manager.py         # YAML config (config.yaml)
   └─ catalog.py         # каталог моделей GigaAM (v3_*)

main.py                  # стрелочное меню запуска лаунчеров
run_*.py                 # тонкие лаунчеры (точки входа)
config.yaml              # настройки batch + live
pyproject.toml           # метаданные пакета и зависимости
Dockerfile               # multi-stage CPU + GPU
docker-compose.yml       # профили cpu/gpu
GigaAM/                  # upstream submodule (pinned)
data/                    # вход + папка live-сессий (gitignored)
output/                  # результаты (gitignored)
models/                  # ONNX-кэш (gitignored)
```
