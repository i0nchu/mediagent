FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /usr/local/bin/

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates libgomp1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/sh mediagent

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN uv sync --locked --no-dev --extra server --extra video \
    && mkdir -p /data /library \
    && chown -R mediagent:mediagent /app /data /library

ENV MEDIAGENT_DATA_DIR=/data \
    MEDIAGENT_LIBRARY_DIR=/library \
    MEDIAGENT_DB_PATH=/data/mediagent.sqlite3 \
    PYTHONUNBUFFERED=1

USER mediagent

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=5)"

ENTRYPOINT ["uv", "run", "--locked", "--no-dev", "--extra", "server", "--extra", "video", "mediagent", "serve", "--host", "0.0.0.0", "--port", "8080"]
