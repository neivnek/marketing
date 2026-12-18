FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive \
    WEB_STUDIO_HOST=0.0.0.0 \
    WEB_STUDIO_PORT=7860 \
    WEB_STUDIO_JOBS_DIR=/tmp/webstudio/jobs \
    WEB_STUDIO_TMP_DIR=/tmp/webstudio/tmp \
    TRANSLATE_DUB_WHISPER_MODEL=base \
    HF_HOME=/tmp/.cache/huggingface \
    XDG_CACHE_HOME=/tmp/.cache

# System dependencies for FFmpeg, OpenCV/RapidOCR, and audio processing
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    git \
    curl \
    libgl1 \
    libglib2.0-0 \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

# Hugging Face Spaces requires running as non-root uid 1000
RUN useradd -m -u 1000 user
WORKDIR /app

COPY --chown=user:user requirements-hf.txt /app/requirements-hf.txt
RUN pip install --upgrade pip && pip install -r /app/requirements-hf.txt

COPY --chown=user:user webapp /app/webapp
COPY --chown=user:user crawVideoYoutube /app/crawVideoYoutube
COPY --chown=user:user pipeline /app/pipeline

RUN mkdir -p /tmp/webstudio/jobs /tmp/webstudio/tmp /tmp/.cache/huggingface \
    && chown -R user:user /tmp/webstudio /tmp/.cache /app

USER user

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://127.0.0.1:7860/api/health || exit 1

CMD ["uvicorn", "webapp.server:app", "--host", "0.0.0.0", "--port", "7860", "--proxy-headers"]
