"""Кэш промежуточных артефактов пайплайна.

Идея: пайплайн пишет рядом со своими артефактами компактные manifest-файлы,
которые описывают, *чем именно* был порождён артефакт. На повторном запуске
ядро сверяет текущие параметры с manifest'ом и пропускает шаг, если ничего
не изменилось.

Что кэшируется:
  • Конвертация в WAV — определяется по существованию выходного WAV
    (см. AudioConverter.convert_to_wav). Manifest не нужен: имя файла
    однозначно определяется по входу + sample_rate/channels из конфига.
  • Сегментация (silero-vad) — manifest segments_dir/manifest.json:
       {
         "wav":      "<абсолютный путь к WAV>",
         "wav_size": <bytes>,
         "wav_mtime": <float>,
         "params":   {target_seconds, min_seconds, max_seconds, min_silence_ms, pad_ms, engine},
         "segments": [ {"path": "...", "start": 0.0, "end": 24.83}, ... ],
         "version":  1
       }
  • Транскрипты — финальный <stem>_gigaam.json уже хранит сегменты со
    start/end/file. Если файл существует и список сегментов совпадает по
    `file` (имена), мы можем возвратить уже готовые тексты и пропустить ASR
    либо перетранскрибировать только недостающие.

Все функции тут чистые: бросают исключения наружу только из-за I/O.
Если manifest повреждён — функция вернёт None, как будто кэша нет.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

MANIFEST_VERSION = 1
SEG_MANIFEST_NAME = "manifest.json"


# ── Сегменты ────────────────────────────────────────────────────────────────


@dataclass
class SegParams:
    """Параметры сегментации, по которым решаем, валиден ли кэш."""

    engine: str = "silero"
    target_seconds: float = 25.0
    min_seconds: float = 5.0
    max_seconds: float = 25.0
    min_silence_ms: int = 300
    pad_ms: int = 200

    @classmethod
    def from_config(cls, seg_cfg: dict) -> "SegParams":
        return cls(
            engine=str(seg_cfg.get("engine", "silero")).lower(),
            target_seconds=float(seg_cfg.get("target_seconds", 25.0)),
            min_seconds=float(seg_cfg.get("min_seconds", 5.0)),
            max_seconds=float(seg_cfg.get("max_seconds", 25.0)),
            min_silence_ms=int(seg_cfg.get("min_silence_ms", 300)),
            pad_ms=int(seg_cfg.get("pad_ms", 200)),
        )


def _seg_manifest_path(segments_dir: Path) -> Path:
    return segments_dir / SEG_MANIFEST_NAME


def _wav_fingerprint(wav: Path) -> Tuple[int, float]:
    st = wav.stat()
    return (int(st.st_size), float(st.st_mtime))


def read_segments_cache(
    segments_dir: Path, wav: Path, params: SegParams
) -> Optional[List[Tuple[Path, float, float]]]:
    """Вернуть список сегментов из manifest'а, если кэш ещё актуален.

    Возвращает None в любом из случаев:
      • manifest отсутствует или нечитаем,
      • WAV изменился (mtime/size),
      • параметры сегментации отличаются от записанных,
      • хотя бы один из перечисленных в manifest WAV-ов сегментов исчез.
    """
    mp = _seg_manifest_path(segments_dir)
    if not mp.exists() or not wav.exists():
        return None
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.debug("manifest %s unreadable: %s", mp, exc)
        return None

    if int(data.get("version", 0)) != MANIFEST_VERSION:
        return None

    size, mtime = _wav_fingerprint(wav)
    if int(data.get("wav_size", -1)) != size:
        return None
    # mtime может «дрожать» на FAT/NTFS из-за разрешения 2 сек.
    if abs(float(data.get("wav_mtime", 0.0)) - mtime) > 2.0:
        return None

    cached_params = data.get("params", {})
    for k, v in asdict(params).items():
        if cached_params.get(k) != v:
            return None

    out: List[Tuple[Path, float, float]] = []
    for entry in data.get("segments", []):
        sp = Path(entry["path"])
        if not sp.is_absolute():
            sp = (segments_dir / sp).resolve()
        if not sp.exists():
            log.debug("cache miss: segment file missing %s", sp)
            return None
        out.append((sp, float(entry["start"]), float(entry["end"])))
    return out or None


def write_segments_cache(
    segments_dir: Path,
    wav: Path,
    params: SegParams,
    segments: List[Tuple[Path, float, float]],
) -> None:
    """Сохранить manifest рядом с WAV-чанками."""
    if not segments:
        return
    segments_dir.mkdir(parents=True, exist_ok=True)
    size, mtime = _wav_fingerprint(wav)
    payload = {
        "version": MANIFEST_VERSION,
        "wav": str(wav.resolve()),
        "wav_size": size,
        "wav_mtime": mtime,
        "params": asdict(params),
        "segments": [
            {"path": p.name, "start": float(s), "end": float(e)}
            for (p, s, e) in segments
        ],
    }
    _seg_manifest_path(segments_dir).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ── Транскрипты ─────────────────────────────────────────────────────────────


def artefact_path(out_stem: Path, extension: str) -> Path:
    """Приклеить расширение к «стему» вывода.

    `Path.with_suffix` заменяет последнюю точечную часть имени, поэтому для
    файла вида «След (zaycev.net)_gigaam» он отрезал бы «.net)_gigaam» и
    транскрипт сохранялся бы как «След (zaycev.txt». Точка в имени исходника —
    норма, поэтому расширение всегда добавляем, а не подменяем.
    """
    return out_stem.with_name(out_stem.name + extension)


def transcript_json_path(out_stem: Path) -> Path:
    return artefact_path(out_stem, ".json")


def read_transcript_cache(
    out_stem: Path,
    segments: List[Tuple[Path, float, float]],
) -> Optional[List[Dict]]:
    """Если уже есть готовый JSON и сегменты в нём совпадают с текущими,
    вернуть запись `segments` из JSON. Иначе None.

    Сравниваем по имени файла-сегмента и (start, end) с округлением до 0.01 сек —
    этого достаточно, т.к. сегментер пишет одни и те же байты при одинаковых
    параметрах.
    """
    jp = transcript_json_path(out_stem)
    if not jp.exists():
        return None
    try:
        data = json.loads(jp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    cached_segs = data.get("segments")
    if not isinstance(cached_segs, list) or len(cached_segs) != len(segments):
        return None

    for cur, cached in zip(segments, cached_segs):
        path, start, end = cur
        if Path(cached.get("file", "")).name != path.name:
            return None
        if abs(float(cached.get("start", 0.0)) - float(start)) > 0.05:
            return None
        if abs(float(cached.get("end", 0.0)) - float(end)) > 0.05:
            return None
        if not isinstance(cached.get("text", None), str):
            return None
    return cached_segs


def merge_partial_results(
    segments: List[Tuple[Path, float, float]],
    cached: Optional[List[Dict]],
) -> Tuple[List[Optional[Dict]], List[int]]:
    """Сопоставить кэш с текущими сегментами по имени файла.

    Возвращает (slots, missing_indices):
      slots[i] — готовый dict из кэша или None,
      missing_indices — индексы сегментов, которые надо транскрибировать.
    """
    slots: List[Optional[Dict]] = [None] * len(segments)
    missing: List[int] = []
    cached_by_name: Dict[str, Dict] = {}
    if cached:
        for c in cached:
            name = Path(c.get("file", "")).name
            if name:
                cached_by_name[name] = c

    for i, (path, start, end) in enumerate(segments):
        c = cached_by_name.get(path.name)
        if (
            c is not None
            and abs(float(c.get("start", 0.0)) - float(start)) <= 0.05
            and abs(float(c.get("end", 0.0)) - float(end)) <= 0.05
            and isinstance(c.get("text"), str)
        ):
            slots[i] = c
        else:
            missing.append(i)
    return slots, missing
