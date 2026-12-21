FROM python:3.12-bullseye AS base
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV BIKESHED_DATA_DIR=/app/spec-data
ENV UV_LINK_MODE=copy

# Get the latest spec-data, then cache it so we don't have to redo this on every rebuild
FROM base AS specdata
RUN mkdir /bikeshed-main
WORKDIR /bikeshed-main
RUN git clone --depth=1 --branch=main https://github.com/speced/bikeshed.git /bikeshed-main
RUN uv pip install --system --editable /bikeshed-main
RUN bikeshed update

FROM base
RUN mkdir -p /app/bikeshed
WORKDIR /app

COPY --from=specdata /app/spec-data /app/spec-data

# Install dependencies first so Docker caches them across code changes.
COPY pyproject.toml uv.lock README.md LICENSE /app/
COPY bikeshed/semver.txt /app/bikeshed/
COPY bikeshed/highlight/LICENSE /app/bikeshed/highlight/
RUN uv sync --locked --no-dev --no-install-project

COPY bikeshed /app/bikeshed
COPY bikeshed.py /app/
RUN uv sync --locked --no-dev

ENV PATH="/app/.venv/bin:$PATH"

COPY .git /app/.git
