FROM ghcr.io/astral-sh/uv:python3.13-alpine AS builder

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --no-dev

COPY app/ app/
RUN uv sync --locked --no-dev


FROM python:3.13-alpine

RUN adduser -D -H -s /sbin/nologin app
WORKDIR /app

COPY --from=builder --chown=app:app /app/.venv .venv
COPY --chown=app:app app/ app/

RUN mkdir -p /data && chown app:app /data
VOLUME /data

USER app

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8100

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100"]
