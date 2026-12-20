# Stage 1: Build React/Vite production bundle
FROM node:20-slim AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Single-container FastAPI + Static Frontend runtime
FROM python:3.11-slim AS runtime
WORKDIR /app

ENV DATA_DIR=/app/data \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Minimal native runtime libraries required by opencv-python-headless / PyMuPDF / Tesseract OCR on Linux
# gosu enables docker-entrypoint.sh to fix mounted volume ownership before dropping to appuser
RUN apt-get update && apt-get install -y --no-install-recommends \
    gosu \
    libglib2.0-0 \
    libgomp1 \
    tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

RUN useradd --create-home --shell /usr/sbin/nologin appuser && \
    mkdir -p /app/data/projects /app/data/imports /app/data/exports /app/data/revisions && \
    chown -R appuser:appuser /app/data

COPY docker-entrypoint.sh /app/docker-entrypoint.sh
RUN sed -i 's/\r$//' /app/docker-entrypoint.sh && chmod +x /app/docker-entrypoint.sh

ENTRYPOINT ["/app/docker-entrypoint.sh"]

EXPOSE 8000

CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers 1 --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1}\""]
