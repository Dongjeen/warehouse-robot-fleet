FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY shared /tmp/shared
COPY plc/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt /tmp/shared && rm -rf /tmp/shared
COPY shared/layout/lines.json /app/layout/lines.json
COPY plc/plc_sim.py .
RUN useradd --create-home plc
USER plc
CMD ["python", "plc_sim.py"]
