# Two images from one file, sharing the Python build:
#   API + web app (default target):  docker build -t ocr-archive-api .
#   Background OCR worker:           docker build --target worker -t ocr-archive-worker .
# Run both with compose.yaml (database, volumes).

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY frontend ./frontend
RUN uv sync --locked --no-dev
# The image runs as an unprivileged user: make everything readable whatever the local file
# modes were (a working tree may contain files only its owner can read).
RUN chmod -R a+rX /app

# Shared runtime: unprivileged user (same UID in both images, so both can use the volume).
FROM python:3.13-slim AS runtime
# A Unicode font for the text pages of "Download both" (app/services/exports.py).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 ocr && mkdir -p /data/documents /data/mail && chown -R ocr:ocr /data
WORKDIR /app
COPY --from=build /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    OCR_STORAGE_PATH=/data/documents \
    OCR_MAIL_SINK_PATH=/data/mail
VOLUME ["/data"]

# Student B's worker: ocrmypdf, Tesseract with language packs, Poppler, Ghostscript, unpaper.
# More languages: --build-arg OCR_LANGUAGE_PACKS="eng deu pol fra" and add them to
# OCR_SUPPORTED_OCR_LANGUAGES.
FROM runtime AS worker
ARG OCR_LANGUAGE_PACKS="eng deu pol fra spa ita por nld ces slk slv hrv srp ron bul hun ukr rus tur ell swe nor dan fin est lav lit cat"
RUN set -eux; \
    packages="tesseract-ocr-osd"; \
    for code in $OCR_LANGUAGE_PACKS; do \
        packages="$packages tesseract-ocr-$(echo "$code" | tr '_' '-')"; \
    done; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ocrmypdf tesseract-ocr $packages poppler-utils ghostscript unpaper; \
    rm -rf /var/lib/apt/lists/*; \
    # The worker reads confidence from ocrmypdf 16's hOCR files.
    ocrmypdf --version | grep -q '^16\.'; \
    tesseract --list-langs

# Neural OCR models (TrOCR, docTR, EasyOCR). CPU-only PyTorch keeps the image
# smaller. Build without them (a much smaller image) with --build-arg INSTALL_NEURAL_MODELS=0 and
# leave OCR_INSTALLED_MODELS at its default. Model weights are downloaded on first use into
# /models, which compose.yaml keeps in a volume.
ARG INSTALL_NEURAL_MODELS=1
ENV HF_HOME=/models/huggingface \
    DOCTR_CACHE_DIR=/models/doctr \
    EASYOCR_MODULE_PATH=/models/easyocr \
    TORCH_HOME=/models/torch
COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /usr/local/bin/uv
RUN set -eux; \
    mkdir -p /models; chown ocr:ocr /models; \
    if [ "$INSTALL_NEURAL_MODELS" = "1" ]; then \
        apt-get update; \
        apt-get install -y --no-install-recommends libgl1 libglib2.0-0; \
        rm -rf /var/lib/apt/lists/*; \
        uv pip install --python /app/.venv/bin/python --no-cache \
            --index-url https://download.pytorch.org/whl/cpu torch torchvision; \
        uv pip install --python /app/.venv/bin/python --no-cache \
            transformers python-doctr easyocr; \
    fi
VOLUME ["/models"]
USER ocr
# Scratch folders for jobs live in /tmp; the job's files are deleted when it ends.
STOPSIGNAL SIGTERM
CMD ["python", "-m", "app.worker"]

# API + web app (the default target, built by a plain `docker build .`).
FROM runtime AS api
ENV FORWARDED_ALLOW_IPS=127.0.0.1
USER ocr
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
# --proxy-headers trusts X-Forwarded-For only from FORWARDED_ALLOW_IPS (the reverse proxy), so
# login throttling sees real client addresses. --no-access-log keeps query strings out of logs.
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--no-access-log", "--timeout-graceful-shutdown", "20"]
