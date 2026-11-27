# REVNEX backend image.
# Build context: ./backend   (see infrastructure/docker-compose.yml)

FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install dependencies first so this layer is cached between code changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Run as an unprivileged user.
RUN groupadd --system revnex && useradd --system --gid revnex --no-create-home revnex

COPY --chown=revnex:revnex alembic.ini ./
COPY --chown=revnex:revnex alembic ./alembic
COPY --chown=revnex:revnex app ./app

USER revnex

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=2).status == 200 else 1)"]

# Migrations are a separate deployment step (`alembic upgrade head`), not part
# of server startup. See the `migrate` service in docker-compose.yml.
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
