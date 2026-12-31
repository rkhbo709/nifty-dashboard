FROM python:3.12-slim

WORKDIR /app

COPY requirements_fresh.txt .
RUN pip install --no-cache-dir -r requirements_fresh.txt

COPY app_fresh ./app_fresh

ENV PORT=8080
CMD ["sh", "-c", "uvicorn app_fresh.main:app --host 0.0.0.0 --port ${PORT}"]
