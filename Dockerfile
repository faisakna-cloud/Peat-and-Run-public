FROM python:3.11-slim

WORKDIR /app

# Install dependencies sistem jika diperlukan
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Salin dependencies penuh (untuk lokal/Docker fallback) dan install
COPY requirements.txt /app/requirements.txt
COPY requirements-local.txt /app/requirements-local.txt
RUN pip install --no-cache-dir -r requirements-local.txt

# Salin seluruh proyek ke /app
COPY . /app

# Beri izin tulis agar Hugging Face non-root user (UID 1000) dan DuckDB dapat berjalan normal
RUN chmod -R 777 /app

# Port standar Hugging Face Spaces
EXPOSE 7860

CMD ["uvicorn", "BACKEND.main:app", "--host", "0.0.0.0", "--port", "7860"]
