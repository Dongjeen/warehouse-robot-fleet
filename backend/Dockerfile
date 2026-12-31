FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY shared /tmp/shared
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt /tmp/shared && rm -rf /tmp/shared
COPY shared/layout /app/layout
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app
RUN useradd --create-home api && mkdir -p /var/lib/fleet/mqtt && chown api /var/lib/fleet/mqtt
USER api
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
