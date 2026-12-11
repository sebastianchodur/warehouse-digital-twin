# One image: the built web UI served by the FastAPI backend.
FROM node:24-slim AS web
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --locked --no-dev
WORKDIR /app
COPY config/ config/
COPY data/ data/
COPY evals/ evals/
COPY --from=web /app/frontend/dist frontend/dist
RUN useradd --create-home twin && chown -R twin /app/evals
USER twin
EXPOSE 8000
WORKDIR /app/backend
# Migrations are best effort: the demo also runs without the database.
CMD ["sh", "-c", "uv run --no-sync alembic upgrade head || echo 'database not reachable, continuing'; exec uv run --no-sync uvicorn twin.api:app --host 0.0.0.0 --port 8000"]
