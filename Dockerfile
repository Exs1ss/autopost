FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=UTC

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# Изменяемые данные живут в томах (см. docker-compose.yml): state/, media/, config.yaml, .env
RUN useradd -m -u 1000 bot && chown -R bot:bot /app
USER bot

EXPOSE 8080
HEALTHCHECK --interval=1m --timeout=5s CMD python -c "import os,sys,urllib.request; sys.exit(0) if not os.environ.get('MEDIA_BASE_URL') else urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('MEDIA_PORT','8080')+'/health', timeout=4)" || exit 1
CMD ["python", "-m", "bot.server"]
