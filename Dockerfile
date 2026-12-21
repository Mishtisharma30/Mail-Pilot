FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py organiser.py ./
COPY templates ./templates

# Run as a non-root user
RUN useradd --create-home appuser
USER appuser

ENV PORT=8000
EXPOSE 8000

# One worker + threads: LLM calls are I/O bound and /api/emails is slow, so allow a long timeout.
CMD ["sh", "-c", "gunicorn app:app --bind 0.0.0.0:${PORT} --workers 1 --threads 4 --timeout 180"]
