# Hangyul Univ API and worker image. Build from the repository root:
#   docker build -f infra/production/Dockerfile -t hangyul-univ-api .
# poppler-utils: document text checks (app/services/extraction.py). No secret is copied or baked in.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils ca-certificates && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --home /srv hangyul
WORKDIR /srv/server
COPY server/pyproject.toml ./
COPY server/app ./app
COPY server/alembic ./alembic
COPY server/alembic.ini ./
COPY server/scripts ./scripts
COPY shared /srv/shared
# Research records the server reads at run time (submission methods, sources, visa routes).
COPY docs/research /srv/docs/research
COPY packages/i18n/locales/en/visaroute.json /srv/packages/i18n/locales/en/visaroute.json
RUN pip install --no-cache-dir . && mkdir -p var && chown hangyul var
USER hangyul
ENV HG_ENV=production PYTHONUNBUFFERED=1
EXPOSE 8001
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "4", "--proxy-headers", "--forwarded-allow-ips", "*"]
