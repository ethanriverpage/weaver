# syntax=docker/dockerfile:1.7
# Weaver: the console is built with Node, the API runs on Python. The final image has no Node,
# no build tools and no dev dependencies, and runs as an unprivileged user.

FROM node:22-slim AS console
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app
# Dependencies first (cached unless the lock changes), then the app.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY alembic.ini ./
RUN uv sync --frozen --no-dev
COPY --from=console /src/frontend/dist ./frontend/dist
COPY docker/entrypoint.sh /usr/local/bin/weaver-entrypoint
RUN useradd --system --uid 10001 --home-dir /app weaver \
    && mkdir -p /app/data && chown weaver /app/data \
    && chmod 0755 /usr/local/bin/weaver-entrypoint

USER weaver
ENV WEAVER_ENV=production \
    WEAVER_AUTO_MIGRATE=false \
    WEAVER_LOG_FORMAT=json
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
ENTRYPOINT ["weaver-entrypoint"]
CMD ["serve"]
