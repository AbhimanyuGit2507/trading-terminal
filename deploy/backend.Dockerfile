FROM python:3.12-slim

# Python compiles every library on each start unless the compiled files ship in the image.
# That took most of a minute on the free plan's tenth of a CPU.
ENV PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev

COPY backend/ ./
RUN .venv/bin/python -m compileall -q app alembic
COPY shared/ /shared/

EXPOSE 8000

# exec: without it the stop signal reaches only the shell, and nothing is saved before the server is killed.
CMD ["sh", "-c", ".venv/bin/alembic upgrade head && exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log --timeout-graceful-shutdown 5"]

