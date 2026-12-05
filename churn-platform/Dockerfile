FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DATA_DIR=/data SAMPLES_DIR=/srv/sample_data
WORKDIR /srv
COPY backend/requirements.txt .
RUN pip install -r requirements.txt
COPY backend/app ./app
COPY sample_data ./sample_data
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN useradd -m app && mkdir -p /data && chown app /data && chmod +x /usr/local/bin/docker-entrypoint.sh
# Accounts, models and uploads live in /data. Mount a persistent disk/volume there or they are lost on every restart.
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:'+__import__('os').environ.get('PORT','8000')+'/api/health', timeout=4)"
ENTRYPOINT ["docker-entrypoint.sh"]
# One worker: jobs run in-process and SQLite is single-writer. Scale vertically or move to Postgres + a queue first.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
