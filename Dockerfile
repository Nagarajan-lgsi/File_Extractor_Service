# ---------------------------------------------------------------------------
# Archive File Extractor Service
# ---------------------------------------------------------------------------
FROM python:3.11-slim

# Non-root user for security
RUN addgroup --system appgroup \
    && adduser --system --ingroup appgroup appuser

WORKDIR /app

# Cache dependency layer separately from source
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy only the application package and entry point
COPY app/ ./app/
COPY wsgi.py .

USER appuser

EXPOSE 8080

CMD ["python", "wsgi.py"]