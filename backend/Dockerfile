ARG DEPENDENCY_STAGE=online-dependencies
FROM python:3.13-slim-bookworm AS base

WORKDIR /app

COPY requirements.txt .

FROM base AS online-dependencies
RUN pip install --no-cache-dir -r requirements.txt

FROM base AS offline-dependencies
RUN --mount=type=bind,from=wheels,source=.,target=/wheels \
    pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt

FROM ${DEPENDENCY_STAGE} AS runtime
COPY app ./app
COPY alembic.ini .
COPY alembic ./alembic
COPY scripts ./scripts
COPY tests ./tests
COPY docs ./docs

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
