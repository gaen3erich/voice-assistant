FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=prod \
    TENANTS_DIR=/app/tenants \
    STATE_DB_PATH=/app/var/state.db \
    ARTIFACTS_DIR=/app/var/artifacts \
    TMP_DIR=/app/var/tmp \
    FONTCONFIG_PATH=/etc/fonts

# ffmpeg нужен для нормализации аудио (ADR-0002),
# libpango/harfbuzz/fontconfig — для WeasyPrint (ADR-0005).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        libharfbuzz0b \
        libfontconfig1 \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app

# Ставим только зависимости: приложение запускается из /app, пакет не нужен.
RUN python -c "import tomllib, pathlib; print('\n'.join(tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt

COPY tenants ./tenants
COPY deploy/certs ./deploy/certs

RUN mkdir -p /app/var/artifacts /app/var/tmp \
    && useradd --create-home --uid 10001 app \
    && chown -R app:app /app/var

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# ADR-0009: один рабочий процесс, задачи выполняются внутри него.
CMD ["python", "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
