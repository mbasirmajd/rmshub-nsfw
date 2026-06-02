FROM python:3.11-slim-bookworm

RUN apt-get update \
  && apt-get install -y --no-install-recommends curl libgomp1 \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code + ONNX weights in app/model (320n.onnx, 640m.onnx) — copy offline before build; no network fetch.
COPY app ./app

ENV PYTHONUNBUFFERED=1 \
    BASIR_NSFW_MODELS_DIR=/app/app/model \
    BASIR_NSFW_MODEL=640m \
    BASIR_NSFW_MIN_SCORE=0.15
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=10s --start-period=180s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8000/ready || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
