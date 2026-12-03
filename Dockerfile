FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=3000 \
    TZ=Europe/Moscow

WORKDIR /app

# gcc нужен, только если для tgcrypto не найдётся готового колеса
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
COPY vendor ./vendor
RUN pip install -r requirements.txt && apt-get purge -y gcc libc6-dev && apt-get autoremove -y

COPY . .

RUN useradd --system --uid 1000 svetofor && mkdir -p /app/logs && chown -R svetofor /app/logs
USER svetofor

EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/health" || exit 1

# Сначала миграции (если база ещё не готова — контейнер перезапустится), затем сервис
CMD ["sh", "-c", "python -m alembic upgrade head && exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
