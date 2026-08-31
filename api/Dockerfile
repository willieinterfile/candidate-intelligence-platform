# Build context is the platform/ root (see docker-compose.yml) so that the
# gateway/ and workers/ packages ship in the same image as the API.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# OS deps: OCR pipeline + audio for transcription.
RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr ocrmypdf ghostscript ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY api/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# The three importable packages + config + migrations.
COPY api/app        ./app
COPY gateway        ./gateway
COPY workers        ./workers
COPY config         ./config
COPY api/alembic.ini ./
COPY api/migrations ./migrations

EXPOSE 8000

# API. The worker service overrides this with:  arq workers.settings.WorkerSettings
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
