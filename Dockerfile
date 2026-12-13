FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY tradescope ./tradescope
COPY web ./web
COPY scripts ./scripts
COPY config.yaml ./
RUN pip install --no-cache-dir --no-deps -e .

VOLUME ["/app/data"]
EXPOSE 8000
CMD ["python", "-m", "tradescope", "serve", "--host", "0.0.0.0", "--port", "8000"]
