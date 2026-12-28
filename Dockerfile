FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TAMIN_DB=/app/data/tamin.db

WORKDIR /app

COPY api/requirements.txt api/requirements.txt
RUN pip install --no-cache-dir -r api/requirements.txt

COPY schema.sql ./schema.sql
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY db ./db
COPY rules ./rules
COPY finance ./finance
COPY tamin_adapter ./tamin_adapter
COPY api ./api

EXPOSE 8000

# در محیط‌هایی که پورت را با PORT تعیین می‌کنند همان استفاده می‌شود.
CMD uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8000}
