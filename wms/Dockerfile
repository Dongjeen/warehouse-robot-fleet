FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY wms/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY wms/wms.py .
RUN useradd --create-home wms
USER wms
EXPOSE 8090
CMD ["uvicorn", "wms:app", "--host", "0.0.0.0", "--port", "8090"]
