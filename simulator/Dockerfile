FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY shared /tmp/shared
COPY simulator/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt /tmp/shared && rm -rf /tmp/shared
COPY shared/layout /app/layout
COPY simulator/sim.py .
RUN useradd --create-home sim
USER sim
CMD ["python", "sim.py"]
