FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY alembic.ini ./
COPY migrations ./migrations
COPY nexus ./nexus
COPY docker-entrypoint.sh ./
RUN useradd --system --uid 10001 nexus && chmod +x docker-entrypoint.sh
USER nexus
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live').status==200 else 1)"
ENTRYPOINT ["./docker-entrypoint.sh"]
# --no-access-log: NEXUS logs every request itself (JSON, no query strings); uvicorn's access log would
# print WebSocket ticket query parameters.
CMD ["uvicorn", "nexus.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-access-log"]
