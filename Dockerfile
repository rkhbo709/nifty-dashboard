FROM python:3.11-slim

WORKDIR /app

# Copy requirements
COPY app_fresh/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy app files
COPY app_fresh/ .

# Expose port (Cloud Run uses 8080 by default)
EXPOSE 8080

# Set environment
ENV PYTHONUNBUFFERED=1

# Run uvicorn
CMD ["python3", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
