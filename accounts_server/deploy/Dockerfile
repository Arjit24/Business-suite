# The Orvel accounts server image. From accounts_server/:
#
#   docker build -f deploy/Dockerfile -t orvel-accounts .
#
# Run it with deploy/compose.yml (gunicorn behind Caddy, Postgres). Every secret comes from the
# environment at run time; nothing secret is in the image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DJANGO_SETTINGS_MODULE=server.settings

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN useradd --system --uid 10001 --no-create-home accounts

USER accounts
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
ENTRYPOINT ["sh", "deploy/entrypoint.sh"]
CMD ["serve"]
