# syntax=docker/dockerfile:1

# ---- build: resolve dependencies from the lockfile with uv ----------------
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first so this layer is cached until uv.lock changes.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# ---- runtime: slim image, non-root user ----------------------------------
FROM python:3.13-slim AS runtime

RUN useradd --create-home --uid 10001 pawpal
WORKDIR /app

COPY --from=build --chown=pawpal:pawpal /app/.venv /app/.venv
COPY --chown=pawpal:pawpal app.py ./

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

# data.json and logs/ are written at runtime; mount a volume to keep them.
RUN mkdir -p logs && chown pawpal:pawpal /app /app/logs
USER pawpal

EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4)"

# Provide ANTHROPIC_API_KEY or GEMINI_API_KEY at run time (never bake keys in):
#   docker run -p 8501:8501 --env-file .env pawpal
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
