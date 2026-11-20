FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
   PYTHONDONTWRITEBYTECODE=1 \
   PIP_NO_CACHE_DIR=1 \
   PIP_DISABLE_PIP_VERSION_CHECK=1 \
   HOME=/tmp

# 1. OS packages (change rarely): Tesseract with the dataset's languages (en/es/de) and Poppler for PDF rendering.
RUN apt-get update \
   && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-spa tesseract-ocr-deu poppler-utils \
   && rm -rf /var/lib/apt/lists/*

RUN useradd --system --user-group --uid 10001 --no-create-home app \
   && mkdir -p /data/incoming

WORKDIR /srv

# 2. Python dependencies (change occasionally).
COPY requirements.txt .
RUN pip install -r requirements.txt

# 3. Application code (changes constantly): last, so edits never trigger a dependency reinstall.
COPY --chown=app:app app/ ./app/

USER app
EXPOSE 8000

# Credentials arrive from the environment at runtime; config/ is mounted read-only at /app/config.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
