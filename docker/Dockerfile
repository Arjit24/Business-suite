# Business Suite server image. From the project root:
#
#   docker build -f docker/Dockerfile -t business-suite .
#   docker run -p 8000:8000 -v suite-data:/data -e SUITE_ALLOWED_HOSTS=localhost business-suite
#
# Data (SQLite database, secret key, uploads, backups) lives in /data; mount a
# volume there. Set DATABASE_URL to use Postgres instead (docker/compose.yml).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DJANGO_SETTINGS_MODULE=suite.settings.server \
    SUITE_DATA_DIR=/data \
    PORT=8000

WORKDIR /app
COPY requirements/ requirements/
RUN pip install -r requirements/server.txt

COPY . .
RUN rm -rf docker/data desktop/tests \
    && SUITE_DATA_DIR=/tmp/build-data python manage.py collectstatic --noinput -v0 \
    && rm -rf /tmp/build-data \
    && useradd --system --uid 10001 --home-dir /data suite \
    && mkdir -p /data && chown suite /data

USER suite
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz', timeout=4)"
ENTRYPOINT ["sh", "docker/entrypoint.sh"]
