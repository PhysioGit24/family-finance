# python:3.13-slim, pinned by digest (Dependabot keeps it current)
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FD_DB_PATH=/data/finance.db
# "today" is the household's day, not the UTC one; override TZ in your compose file if you live elsewhere
ENV TZ=Asia/Jerusalem

RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --no-create-home app \
    && install -d -o app -g app -m 700 /data

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY LICENSE .
COPY app ./app

USER app
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --start-interval=2s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"]
