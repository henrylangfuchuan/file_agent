FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock ./
RUN python -m pip install -r requirements.lock

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data/files \
    && chown -R app:app /data/files

COPY --chown=app:app alembic.ini projects.yaml ./
COPY --chown=app:app app ./app
COPY --chown=app:app migrations ./migrations

USER 10001:10001
EXPOSE 8000

CMD ["python", "-m", "app.migrate"]
