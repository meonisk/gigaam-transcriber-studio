"""Постпроцесс ONNX-файлов: уникализация имён.

Проблема: для некоторых моделей (например, RNN-T декодер v3_e2e_rnnt)
torch.onnx (dynamo-экспорт `torch.export.export(...)`) даёт граф, в котором
одно и то же имя используется несколько раз — как initializer, как выход
ноды, как value_info — одновременно. ORT при загрузке такого графа падает
с `Load model from ... failed: This is an invalid model. Error: Duplicate
definition of name (h).`

Фикс: пройти по нодам в порядке объявления (это и есть топологический порядок
для корректно сериализованного ONNX) и сделать имена уникальными в стиле SSA:

    1) Начальный «scope» = имена initializer'ов + входов графа.
    2) Для каждой ноды:
        a) переписать `node.input[i]` на «текущий алиас» (тот, что виден сейчас).
        b) Для каждого `node.output[i]`:
              - если имя уже занято в scope, дать ему уникальный суффикс;
              - запомнить алиас в scope.
    3) Переписать имена graph.output на их «последний алиас».
    4) Очистить value_info — ORT при load_inference_model заново их выведет.

Это не «исправляет» функциональную ошибку экспорта (если она есть),
но даёт ORT шанс загрузить модель. Если после фикса ORT всё ещё ругается —
имена тут ни при чём, это другая проблема экспорта.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable, List

log = logging.getLogger(__name__)


def _unique_name(base: str, taken: set[str]) -> str:
    """Подобрать `base_rN` так, чтобы он не пересекался с taken."""
    k = 1
    while True:
        cand = f"{base}_r{k}"
        if cand not in taken:
            return cand
        k += 1


def make_names_unique_in_graph(graph) -> int:
    """Переименовать дубликаты в graph (in-place). Вернуть число переименований.

    Работает с onnx.GraphProto. Вызывается из make_names_unique_in_file.
    """
    from onnx import GraphProto                                              # noqa: F401

    # 1) static-names: initializer + входы графа.
    scope: set[str] = set()
    for t in graph.initializer:
        scope.add(t.name)
    for v in graph.input:
        scope.add(v.name)
    # «Текущий алиас» для имени, актуальный на этом шаге обхода.
    alias: dict[str, str] = {n: n for n in scope}

    rewrites = 0
    for node in graph.node:
        # a) Перевести inputs на текущий алиас.
        for i, name in enumerate(node.input):
            if name and name in alias and alias[name] != name:
                node.input[i] = alias[name]

        # b) Уникализировать outputs.
        for i, name in enumerate(node.output):
            if not name:
                continue
            if name in scope:
                new = _unique_name(name, scope)
                node.output[i] = new
                scope.add(new)
                alias[name] = new
                rewrites += 1
            else:
                scope.add(name)
                alias[name] = name

    # 3) Имена graph.output — взять «последний алиас».
    for v in graph.output:
        if v.name in alias and alias[v.name] != v.name:
            v.name = alias[v.name]

    # 4) value_info полагается на старые имена → очистим, ORT восстановит.
    del graph.value_info[:]

    # Subgraphs (If / Loop) — рекурсивно пройти атрибуты-graphs.
    for node in graph.node:
        for attr in node.attribute:
            if attr.type == 5:                  # GRAPH
                rewrites += make_names_unique_in_graph(attr.g)
            elif attr.type == 10:               # GRAPHS (list)
                for g in attr.graphs:
                    rewrites += make_names_unique_in_graph(g)

    return rewrites


def make_names_unique_in_file(path: Path) -> int:
    """Прочитать ONNX, починить, перезаписать. Вернуть число переименований."""
    import onnx

    m = onnx.load(str(path), load_external_data=False)
    rewrites = make_names_unique_in_graph(m.graph)
    if rewrites:
        # external_data сохраняется как отдельный *.onnx.data рядом
        ext_data = f"{path.name}.data"
        save_kwargs = {}
        if (path.parent / ext_data).exists():
            save_kwargs.update(
                save_as_external_data=True,
                all_tensors_to_one_file=True,
                location=ext_data,
                size_threshold=1024,
                convert_attribute=False,
            )
        onnx.save(m, str(path), **save_kwargs)
    return rewrites


def fix_onnx_dir(onnx_dir: Path) -> List[tuple[Path, int]]:
    """Прогнать make_names_unique_in_file для всех *.onnx в директории.

    Возвращает [(path, rewrites), ...] — сколько имён переименовано в каждом файле.
    Файлы без дубликатов остаются нетронутыми (rewrites=0).
    """
    out: List[tuple[Path, int]] = []
    for p in sorted(onnx_dir.glob("*.onnx")):
        try:
            n = make_names_unique_in_file(p)
        except Exception as exc:                                            # pragma: no cover
            log.warning("onnx_fix: %s — пропускаю, %s", p.name, exc)
            n = -1
        out.append((p, n))
    return out


def validate_onnx_loadable(onnx_dir: Path) -> tuple[bool, str]:
    """Попытаться открыть каждый *.onnx через onnxruntime.

    Возвращает (ok, message). При успехе message пустой.
    """
    try:
        import onnxruntime as ort
    except ImportError as exc:
        return (True, f"onnxruntime не установлен ({exc}); пропуск проверки.")

    for p in sorted(onnx_dir.glob("*.onnx")):
        try:
            ort.InferenceSession(str(p), providers=["CPUExecutionProvider"])
        except Exception as exc:
            return (False, f"{p.name}: {str(exc).splitlines()[0]}")
    return (True, "")
