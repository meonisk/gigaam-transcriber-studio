# GigaAM Transcriber

Современный CLI и Web UI поверх [GigaAM](https://github.com/salute-developers/GigaAM)
для русскоязычной транскрипции с **умной нарезкой по паузам** (silero-vad)
и **ONNX-ускорением**.

---

## Установка

```bash
pip install -e .
# ffmpeg должен быть в PATH:
#   Ubuntu/Debian: sudo apt install ffmpeg
#   Windows:       winget install ffmpeg
```

После `pip install -e .` доступна точка входа `gigaam-cli` (плюс работает
`python main.py`).

## Быстрый старт (CLI)

```bash
# Полный пайплайн (конвертация → сегменты → текст → JSON/TXT/SRT)
python main.py transcribe data/lecture.mp3

# Выбор модели + ускорение через ONNX
python main.py transcribe data/lecture.mp3 --model v3_e2e_rnnt --backend onnx

# Что за модели вообще бывают
python main.py models
python main.py models v3_e2e_rnnt    # подробное описание

# Только сегментация (умная, по паузам)
python main.py segment converted/lecture.wav --target 25 --silence 300
```

Без аргументов запустится **интерактивное меню со стрелками**: пункты выбираются
↑/↓ + Enter, путь к файлу с автодополнением по Tab, выбор модели — со встроенным
описанием каждого варианта и пометкой `✓ кэш` для уже скачанных весов.

## Web UI

```bash
python main.py serve
# → http://localhost:7860
```

Drag-&-drop файла, выбор модели с подсказками, скачивание `.txt`/`.json`/`.srt`.

## TUI (полноэкранный, со вкладками)

```bash
python main.py tui
```

Полноценное приложение в терминале на Textual: 5 вкладок (Файл / Модель /
Сегментация / Производительность / Запуск), мышь, навигация по `Tab`,
горячие клавиши:

- **Ctrl+R** — запустить пайплайн
- **Ctrl+S** — сохранить выбор в `config.yaml`
- **q** — выход

При выборе модели справа в реальном времени появляется её описание
(скорость, VRAM, нужен ли экспорт ONNX). Лог пайплайна стримится прямо
во вкладке «Запуск».

## Модели GigaAM

| Версия | Когда выбирать |
|---|---|
| `v3_ctc` | Быстрый базовый ASR без пунктуации (рекомендуется для длинных лекций при дефиците VRAM). |
| `v3_rnnt` | Точнее CTC на разговорной речи, без пунктуации. |
| `v3_e2e_ctc` | CTC + встроенная пунктуация и нормализация чисел. |
| **`v3_e2e_rnnt`** | **По умолчанию**. Лучшее качество + пунктуация. |
| `v3_ssl` | Foundation-модель (эмбеддинги). **Не для транскрипции** — для дообучения и поиска. |

Веса автоматически скачиваются GigaAM в `~/.cache/gigaam/<version>.ckpt` при
первом обращении.

## ONNX-ускорение

```bash
python main.py export-onnx v3_e2e_rnnt        # ~30 сек, кладёт в ./models/onnx/v3_e2e_rnnt/
python main.py transcribe lecture.mp3 --backend onnx
```

На GPU дает 2-3× относительно PyTorch для CTC, 3-4× для RNN-T (`onnxruntime-gpu`).

> **Triton Inference Server / TensorRT** — официальные скрипты от GigaAM
> лежат в [`triton_scripts/`](https://github.com/salute-developers/GigaAM/tree/main/triton_scripts)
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
перекачиваются между запусками.

## Конфигурация

```bash
python main.py config show
python main.py config get model.version
python main.py config set segmenter.target_seconds 20
```

Файл — `config.yaml` в корне проекта. Все ключи имеют разумные дефолты.

## Структура

```
src/gigaam_transcriber/
├─ core/
│  ├─ transcriber.py   # обёртка GigaAM (PyTorch / ONNX)
│  ├─ converter.py     # ffmpeg → WAV (16k mono)
│  └─ segmenter.py     # silero-vad умная нарезка
├─ ui/
│  ├─ cli.py           # Typer + Rich CLI
│  ├─ tui.py           # Textual TUI
│  ├─ webui.py         # Gradio Web UI
│  └─ pickers.py       # интерактивные меню (questionary)
└─ config/
   ├─ manager.py       # YAML config (config.yaml)
   └─ catalog.py       # каталог моделей GigaAM (v3_*)

scripts/
└─ download_models.py  # офлайн-скачивание GigaAM/Whisper/Vosk/NeMo

main.py                # тонкий launcher (точка входа)
config.yaml            # настройки пайплайна
pyproject.toml         # метаданные пакета и зависимости
Dockerfile             # multi-stage CPU + GPU
docker-compose.yml     # профили cpu/gpu
GigaAM/                # upstream submodule (pinned)
data/                  # вход (gitignored)
output/                # результаты (gitignored)
models/                # ONNX-кэш (gitignored)
tests/                 # (зарезервировано)
docs/                  # (зарезервировано)
```
