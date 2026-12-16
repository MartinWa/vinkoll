# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.13.16@sha256:492bbd8e3e2c99944a4c1d7b27710e89394d969552b744997797029223094c09 AS uv-bin
FROM python:3.14.11-slim-bookworm@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7 AS os-base
# Pull current Debian fixes: the pinned digest lags the point release its tag names.
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

FROM os-base AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Bookworm's stock SQLite predates the WAL-reset fix. Build the verified fixed library.
FROM base AS sqlite-build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:81f5be397049b0cae1b167f2225af7646fc0f82e4a9b3c48c9ea3a533e21d77a \
    https://www.sqlite.org/2026/sqlite-autoconf-3510300.tar.gz /tmp/sqlite.tar.gz
RUN tar -xzf /tmp/sqlite.tar.gz -C /tmp \
    && cd /tmp/sqlite-autoconf-3510300 \
    && ./configure --prefix=/opt/sqlite --enable-threadsafe --disable-static \
    && make -j2 && make install

FROM base AS dependencies
COPY --from=uv-bin /uv /bin/uv
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv export --locked --no-dev --no-emit-project -o /tmp/requirements.txt \
    && python -m pip install --no-cache-dir --require-hashes --prefix=/opt/python -r /tmp/requirements.txt

FROM base AS runtime
ENV LD_LIBRARY_PATH=/opt/sqlite/lib VINKOLL_DATA_DIR=/data
COPY --from=sqlite-build /opt/sqlite/lib /opt/sqlite/lib
COPY --from=dependencies /opt/python /usr/local
WORKDIR /app
RUN mkdir /data && chown 1000:1000 /data
COPY tools/check_runtime.py /app/tools/check_runtime.py
RUN python /app/tools/check_runtime.py

FROM runtime AS development
# git lets tools/check_no_private_data.py read the bind-mounted checkout's index.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && git config --system --add safe.directory /app \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv-bin /uv /bin/uv
COPY pyproject.toml uv.lock ./
RUN uv export --locked --only-group dev --no-emit-project -o /tmp/dev-requirements.txt \
    && python -m pip install --no-cache-dir --require-hashes -r /tmp/dev-requirements.txt
ENV RUFF_CACHE_DIR=/tmp/ruff \
    PYTEST_ADDOPTS="-o cache_dir=/tmp/pytest-cache"
COPY . /app
USER 1000:1000
ENTRYPOINT ["python", "-m", "tools.dev_entrypoint"]
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

FROM runtime AS production
ARG VINKOLL_VERSION=development
ENV DJANGO_SETTINGS_MODULE=vinkoll.settings.production
LABEL org.opencontainers.image.licenses="PolyForm-Noncommercial-1.0.0" \
    org.opencontainers.image.version="$VINKOLL_VERSION"
# The shipped image serves requests only; pip is extra attack surface and dev tooling.
RUN python -m pip uninstall --yes pip
COPY manage.py /app/manage.py
COPY vinkoll /app/vinkoll
COPY cellar /app/cellar
COPY core /app/core
COPY integrations /app/integrations
COPY templates /app/templates
COPY static /app/static
COPY locale /app/locale
COPY LICENSE NOTICE /app/
COPY tools/__init__.py tools/check_production.py tools/healthcheck.py /app/tools/
RUN VINKOLL_SECRET_KEY=synthetic-build-only-key-never-use-for-runtime-00000000000000000000 \
    VINKOLL_ALLOWED_HOSTS=build.invalid VINKOLL_CSRF_TRUSTED_ORIGINS=https://build.invalid \
    python manage.py collectstatic --noinput
USER 1000:1000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD python -c "import urllib.request; r=urllib.request.Request('http://127.0.0.1:8000/healthz/', headers={'Host': __import__('os').environ['VINKOLL_ALLOWED_HOSTS'].split(',')[0]}); urllib.request.urlopen(r, timeout=3)"
CMD ["python", "-m", "vinkoll.server"]
