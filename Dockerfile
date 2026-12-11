# Tiepoint: the API plus the built web app, as one container.
# Works on x86 and Arm (for example Oracle Cloud's free Ampere VMs): every package
# ships prebuilt wheels with GDAL inside, so no compilers or system GDAL are needed
# (only libexpat, which the rasterio and pyogrio wheels expect from the system).
#
#   docker build -t tiepoint .
#   docker build -t tiepoint --build-arg WITH_AI=true .   # also the assistant's chat providers
#
# See docs/deploy.md for running it with docker compose.

# Stage 1: build the web app.
# The web app is plain files, so build it on the build machine's own platform even when
# cross-building the image for Arm.
FROM --platform=$BUILDPLATFORM node:22-slim AS web
WORKDIR /web
COPY gios-react/package.json gios-react/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY gios-react/ ./
RUN npm run build

# Stage 2: the API, which also serves the built web app.
FROM python:3.11-slim

ARG WITH_AI=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TIEPOINT_DATABASE_URL=sqlite:////app/data/gios.db

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libexpat1 \
    && rm -rf /var/lib/apt/lists/*

# Exact versions from requirements.lock; the optional AI providers only when asked for.
COPY requirements.txt requirements.lock requirements-ai.txt ./
# The packages' own test suites (about 120 MB) are removed; the server never uses them.
RUN pip install --only-binary=:all: -r requirements.lock \
    && if [ "$WITH_AI" = "true" ]; then pip install -c requirements.lock -r requirements-ai.txt; fi \
    && find /usr/local/lib/python3.11/site-packages -type d -name tests -prune -exec rm -rf {} +

COPY . .
COPY --from=web /web/dist ./gios-react/dist

# Run as an unprivileged user. These three folders hold everything the server writes
# (the user database, uploads, drone jobs and results, caches); docker compose mounts
# volumes on them so they survive restarts and upgrades.
RUN useradd --create-home --uid 10001 tiepoint \
    && mkdir -p data/uploads app/data/uploads .gios_cache \
    && chown -R tiepoint:tiepoint data app/data .gios_cache
USER tiepoint
VOLUME ["/app/data", "/app/app/data", "/app/.gios_cache"]

EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8000'), timeout=4)" || exit 1

# One worker on purpose: the drone job queue and the alert scheduler run inside the process.
# Hosts such as Render pass the port in $PORT.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips=*"]
