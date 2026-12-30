# syntax=docker/dockerfile:1.7
# Hangyul Univ backend (FastAPI API + background worker share this image).
#
# Build context: the repository root (CI builds a clean checkout; never a dirty working tree).
#
#   docker build -f server/Dockerfile --target runtime -t hangyul-univ-api .   # production image
#   docker build -f server/Dockerfile --target test    -t hangyul-univ-test .  # + locked test deps
#
# Only server/ plus the runtime data files the server reads are copied; the four Vite
# frontends stay on Vercel and never enter this image. The "test" stage is the runtime image
# plus hash-locked test dependencies and the test suite — it is never deployed.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

FROM ${PYTHON_IMAGE} AS build
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
# Hashed lock: two builds of one commit install exactly the same files (aarch64 and x86_64).
COPY server/requirements.lock ./requirements.lock
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --require-hashes -r requirements.lock
COPY server/pyproject.toml ./
COPY server/app ./app
RUN /opt/venv/bin/pip install --no-deps . && /opt/venv/bin/pip check

FROM ${PYTHON_IMAGE} AS runtime
# poppler-utils: pdftotext/pdfinfo for document checks (app/services/extraction.py).
# tini: PID 1 that forwards SIGTERM so uvicorn drains in-flight requests on stop.
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils ca-certificates tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home /srv --shell /usr/sbin/nologin hangyul

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH \
    HG_ENV=production \
    HG_LOG_FORMAT=json

COPY --from=build /opt/venv /opt/venv

# The server imports `app` from its working directory and finds the repository's data
# files relative to it (../shared, ../docs/research, ../packages/...), so keep that layout.
WORKDIR /srv/server
COPY server/app ./app
COPY server/alembic ./alembic
COPY server/alembic.ini ./
COPY server/scripts ./scripts
COPY shared /srv/shared
COPY docs/research /srv/docs/research
COPY packages/i18n/locales/en/visaroute.json /srv/packages/i18n/locales/en/visaroute.json

# Local upload dir exists only for development fallbacks; production stores files in S3.
RUN mkdir -p var && chown hangyul var
USER 10001
EXPOSE 8001

HEALTHCHECK --interval=20s --timeout=5s --start-period=40s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
# Proxy headers are trusted only from the edge network (set by FORWARDED_ALLOW_IPS at run time).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers ${UVICORN_WORKERS:-2} --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1}\" --timeout-graceful-shutdown 25 --timeout-worker-healthcheck 30"]

# --- test: the exact runtime image + locked test dependencies + the suite (CI and local runs) ---
FROM runtime AS test
USER root
COPY server/requirements-test.lock /tmp/requirements-test.lock
RUN /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /tmp/requirements-test.lock && rm /tmp/requirements-test.lock
COPY server/pyproject.toml /srv/server/pyproject.toml
COPY server/tests /srv/server/tests
# Repository documents and locale files some tests read (release gates, translations).
COPY docs /srv/docs
COPY packages/i18n/locales /srv/packages/i18n/locales
USER 10001
HEALTHCHECK NONE
CMD ["python", "-m", "pytest"]
