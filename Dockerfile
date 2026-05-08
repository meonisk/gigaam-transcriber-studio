# syntax=docker/dockerfile:1.6
#
# Multi-stage Dockerfile for GigaAM Transcriber.
#
# Targets:
#   - cpu  (default): python:3.11-slim + CPU-only PyTorch & onnxruntime
#   - gpu: nvidia/cuda runtime + onnxruntime-gpu + CUDA-enabled PyTorch
#
# Build:
#   docker build -t gigaam-cli:cpu --target cpu .
#   docker build -t gigaam-cli:gpu --target gpu .
#

# ───────────────────────── CPU ─────────────────────────

FROM python:3.11-slim AS cpu

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    GIGAAM_CACHE_DIR=/cache/gigaam \
    HF_HOME=/cache/huggingface

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg git \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install minimal deps for CPU image (no NVIDIA wheels).
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir \
        typer rich PyYAML soundfile numpy \
        onnx onnxruntime gradio silero-vad \
        torch torchaudio --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir \
        "git+https://github.com/salute-developers/GigaAM.git@8e788800237b6ddaf94763cf70b0b154e35fb834#egg=gigaam"

COPY . /app

VOLUME ["/cache/gigaam", "/data", "/output"]
EXPOSE 7860

ENTRYPOINT ["python", "-m", "main"]
CMD ["serve", "--host", "0.0.0.0", "--port", "7860"]


# ───────────────────────── GPU ─────────────────────────

FROM nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04 AS gpu

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive \
    GIGAAM_CACHE_DIR=/cache/gigaam \
    HF_HOME=/cache/huggingface

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        python3.11 python3.11-venv python3-pip ffmpeg git ca-certificates \
 && update-alternatives --install /usr/bin/python python /usr/bin/python3.11 1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir \
        typer rich PyYAML soundfile numpy \
        onnx onnxruntime-gpu gradio silero-vad \
 && pip install --no-cache-dir \
        torch torchaudio --index-url https://download.pytorch.org/whl/cu124 \
 && pip install --no-cache-dir \
        "git+https://github.com/salute-developers/GigaAM.git@8e788800237b6ddaf94763cf70b0b154e35fb834#egg=gigaam"

COPY . /app

VOLUME ["/cache/gigaam", "/data", "/output"]
EXPOSE 7860

ENTRYPOINT ["python", "-m", "main"]
CMD ["serve", "--host", "0.0.0.0", "--port", "7860"]
