# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

ARG BUILD_SHA=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/data/huggingface \
    HF_HUB_DISABLE_SYMLINKS_WARNING=1 \
    DOTINVENTORY_BUILD=${BUILD_SHA}

WORKDIR /app

# onnxruntime wants OpenMP; everything else is pure Python wheels.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY dotinventory ./dotinventory
COPY run_bot.py ./

# Optional: bake the ~430 MB model into the image so the first start is instant.
# Leave it at 0 and mount a volume on /data/huggingface instead.
ARG PREFETCH_MODEL=0
RUN if [ "$PREFETCH_MODEL" = "1" ]; then \
        python -c "from dotinventory import BackgroundRemover; BackgroundRemover().warmup()"; \
    fi

RUN useradd --create-home --uid 10001 bot \
    && mkdir -p /data/huggingface \
    && chown -R bot:bot /data /app

USER bot
VOLUME ["/data/huggingface"]

ENTRYPOINT ["python", "run_bot.py"]