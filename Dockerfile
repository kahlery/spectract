# Spectract in one image: the React UI is built and served by the FastAPI app on one port.
# Works on any container host (Render, Railway, Fly.io, a VM with Docker, ...).
#
#   docker build -t spectract .
#   docker run -p 8000:8000 -v spectract-data:/data -e SPECTRACT_ACCESS_TOKEN=... spectract

FROM node:22-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY backend/pyproject.toml backend/
COPY backend/spectract backend/spectract
RUN pip install --no-cache-dir "./backend[postgres]"
COPY dataset/shopcore-base dataset/shopcore-base
COPY dataset/regression dataset/regression
COPY dataset/tasks dataset/tasks
COPY dataset/build_dataset.py dataset/
RUN python dataset/build_dataset.py >/dev/null
COPY eval/results eval/results
COPY --from=ui /ui/dist /app/static

# Run as an unprivileged user: the code of every analysed pull request executes inside this container.
RUN useradd --create-home --uid 10001 spectract && mkdir -p /data && chown -R spectract /data /app
USER spectract

ENV SPECTRACT_STATIC_DIR=/app/static \
    SPECTRACT_DATASET_DIR=/app/dataset/generated \
    SPECTRACT_EVAL_DIR=/app/eval/results \
    SPECTRACT_DATA_DIR=/data \
    SPECTRACT_CACHE_DIR=/data/cache \
    SPECTRACT_LLM_LOG=/data/cache/llm-calls.jsonl \
    DATABASE_URL=sqlite:////data/spectract.db \
    SPECTRACT_ENV_FILE=/data/.env
VOLUME /data
EXPOSE 8000
CMD ["sh", "-c", "exec spectract serve --host 0.0.0.0 --port ${PORT:-8000}"]
