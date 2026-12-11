# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
FROM ${PYTHON_IMAGE} AS base

COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY mass_assistant ./mass_assistant
RUN uv sync --locked --no-dev \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home app \
    && mkdir -p /app/tmp /app/.langgraph_api \
    && chown app:app /app /app/tmp /app/.langgraph_api
COPY docker/langgraph.json ./langgraph.docker.json

FROM base AS test
COPY tests ./tests
RUN uv sync --locked --group dev
USER app
CMD ["python", "-m", "pytest", "-q"]

FROM base AS runtime
USER app
EXPOSE 2024 8501
CMD ["python", "-X", "utf8", "-m", "langgraph_cli", "dev", "--config", "/app/langgraph.docker.json", "--host", "0.0.0.0", "--port", "2024", "--no-browser", "--no-reload"]
