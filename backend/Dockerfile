FROM python:3.11-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY app ./app
COPY graph ./graph
COPY integrations ./integrations
COPY models ./models
COPY persistence ./persistence
COPY prompts ./prompts
COPY services ./services
COPY workflows ./workflows

ENV PATH="/app/.venv/bin:$PATH" ARXIV_SCOUT_DATABASE_PATH=/data/arxiv_scout.db
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"

RUN useradd --system --create-home scout && mkdir -p /data && chown scout /data
VOLUME /data
USER scout

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
