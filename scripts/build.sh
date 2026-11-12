#! /usr/bin/env sh

# Exit in case of error
set -e

dotenv_value() {
    [ -f .env ] || return 0
    grep -E "^$1=" .env | tail -n 1 | cut -d= -f2- | tr -d "\"'\r" || true
}

# Exported so docker-compose.build.yml can hand them to the build as BuildKit secrets.
MAXMIND_GEOIP_ACCOUNT_ID=${MAXMIND_GEOIP_ACCOUNT_ID:-$(dotenv_value MAXMIND_GEOIP_ACCOUNT_ID)}
MAXMIND_GEOIP_LICENSE_KEY=${MAXMIND_GEOIP_LICENSE_KEY:-$(dotenv_value MAXMIND_GEOIP_LICENSE_KEY)}
export MAXMIND_GEOIP_ACCOUNT_ID MAXMIND_GEOIP_LICENSE_KEY
# Busts the layer cache so every build pulls the latest GeoLite2 release.
GEOLITE2_REFRESH=$(date +%s)
export GEOLITE2_REFRESH

DOCKER_IMAGE_BACKEND=${DOCKER_IMAGE_BACKEND?Variable not set} \
TAG=${TAG-latest} \
docker-compose \
-f docker-compose.yml \
-f docker-compose.build.yml \
build

