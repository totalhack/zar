FROM tiangolo/uvicorn-gunicorn-fastapi:python3.11-slim-2023-06-05

WORKDIR /app/

RUN sed -i 's|http://deb.debian.org|https://archive.debian.org|g' /etc/apt/sources.list \
    && apt-get update \
    && apt-get -y install --no-install-recommends gcc curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN sed -i \
    -e 's|^mozilla/emSign_ECC_Root_CA_-_G3.crt|!&|' \
    -e 's|^mozilla/Comodo_AAA_Services_root.crt|!&|' \
    /etc/ca-certificates.conf \
    && update-ca-certificates --fresh

# Install Poetry
RUN curl -sSL https://install.python-poetry.org/ | POETRY_HOME=/opt/poetry python3 && \
    cd /usr/local/bin && \
    ln -s /opt/poetry/bin/poetry && \
    poetry config virtualenvs.create false

# Copy poetry.lock* in case it doesn't exist in the repo
COPY ./app/pyproject.toml ./app/poetry.lock* /app/

# Allow installing dev dependencies to run tests
ARG INSTALL_DEV=false
RUN bash -c "if [ $INSTALL_DEV == 'true' ] ; then poetry install --no-root ; else poetry install --no-root --without dev ; fi"

COPY ./app /app

ENV PYTHONPATH=/app

# Changing this value forces the download below to re-run instead of using the layer cache.
ARG GEOLITE2_REFRESH=
# Credentials come from BuildKit secrets (never ARG/ENV) so they stay out of image history.
RUN --mount=type=secret,id=maxmind_account_id \
    --mount=type=secret,id=maxmind_license_key \
    if [ -s /run/secrets/maxmind_account_id ] && [ -s /run/secrets/maxmind_license_key ]; then \
        mkdir -p /app/custom \
        && curl -fsSL -u "$(cat /run/secrets/maxmind_account_id):$(cat /run/secrets/maxmind_license_key)" \
            "https://download.maxmind.com/geoip/databases/GeoLite2-City/download?suffix=tar.gz" \
        | tar -xz --strip-components=1 --wildcards -C /app/custom '*/GeoLite2-City.mmdb'; \
    else \
        echo "MaxMind secrets not provided; skipping GeoLite2-City download"; \
    fi
