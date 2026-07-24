FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts

# Persist the SQLite DB on a mounted volume at /data.
ENV DATABASE_PATH=/data/projects.db
VOLUME ["/data"]

EXPOSE 8080

# $PORT is provided by most PaaS platforms; default to 8080 locally.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
