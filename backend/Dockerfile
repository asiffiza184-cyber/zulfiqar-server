FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    REQUIRE_HTTPS=true \
    ALLOW_INSECURE_LOOPBACK=false \
    ZFQ_ENVIRONMENT=hosted \
    ZFQ_DATA_DIR=/var/lib/zulfiqar \
    SYNC_GATEWAY_DB=/var/lib/zulfiqar/sync_gateway.sqlite3 \
    ADMIN_SECURITY_DB=/var/lib/zulfiqar/admin_security.sqlite3

WORKDIR /srv/zulfiqar
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /var/lib/zulfiqar \
    && chown -R appuser:appuser /var/lib/zulfiqar /srv/zulfiqar
COPY app ./app
COPY run_hosted.py ./run_hosted.py
USER appuser
VOLUME ["/var/lib/zulfiqar"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD python -c "import os,urllib.request; host=os.getenv('ALLOWED_HOSTS','localhost').split(',')[0].strip(); req=urllib.request.Request('http://127.0.0.1:'+os.getenv('PORT','8000')+'/health/ready', headers={'Host':host}); urllib.request.urlopen(req, timeout=3)" || exit 1
CMD ["python", "run_hosted.py"]
