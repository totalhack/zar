#! /usr/bin/env bash

set -euo pipefail

ALLOW_MISSING=0
if [[ "${1:-}" == "--allow-missing" ]]; then
    ALLOW_MISSING=1
    shift
fi

EDITION_ID="${MAXMIND_GEOIP_EDITION_ID:-GeoLite2-City}"
DEST_PATH="${1:-backend/app/custom/GeoLite2-City.mmdb}"
VERSION_FILE="${DEST_PATH}.version"
DOWNLOAD_URL="https://download.maxmind.com/geoip/databases/${EDITION_ID}/download?suffix=tar.gz"

ACCOUNT_ID="${MAXMIND_GEOIP_ACCOUNT_ID:-}"
LICENSE_KEY="${MAXMIND_GEOIP_LICENSE_KEY:-}"

if [[ ( -z "${ACCOUNT_ID}" || -z "${LICENSE_KEY}" ) && -f .env ]]; then
    ACCOUNT_ID="${ACCOUNT_ID:-$(grep -E '^MAXMIND_GEOIP_ACCOUNT_ID=' .env | tail -n 1 | cut -d= -f2- | tr -d "\"'\r" || true)}"
    LICENSE_KEY="${LICENSE_KEY:-$(grep -E '^MAXMIND_GEOIP_LICENSE_KEY=' .env | tail -n 1 | cut -d= -f2- | tr -d "\"'\r" || true)}"
fi

if [[ -z "${ACCOUNT_ID}" || -z "${LICENSE_KEY}" ]]; then
    if [[ -s "${DEST_PATH}" ]]; then
        echo "Warning: MaxMind credentials not set; keeping existing ${DEST_PATH}" >&2
        exit 0
    fi
    if [[ "${ALLOW_MISSING}" == "1" ]]; then
        echo "Warning: MaxMind credentials not set; skipping ${DEST_PATH} download" >&2
        exit 0
    fi
    echo "Error: MAXMIND_GEOIP_ACCOUNT_ID and MAXMIND_GEOIP_LICENSE_KEY are required to download ${DEST_PATH}" >&2
    exit 1
fi

REMOTE_VERSION=""
if REMOTE_HEADERS="$(curl -fsSLI --connect-timeout 10 --max-time 30 -u "${ACCOUNT_ID}:${LICENSE_KEY}" "${DOWNLOAD_URL}" 2>/dev/null)"; then
    REMOTE_VERSION="$(printf '%s\n' "${REMOTE_HEADERS}" | awk '
        BEGIN { IGNORECASE = 1 }
        /^HTTP\// { cd = ""; lm = "" }
        /^content-disposition:/ { sub(/\r$/, ""); cd = $0 }
        /^last-modified:/ { sub(/\r$/, ""); lm = $0 }
        END { if (cd || lm) printf "%s|%s", cd, lm }
    ')"
fi

if [[ -n "${REMOTE_VERSION}" && -s "${DEST_PATH}" && -f "${VERSION_FILE}" ]]; then
    LOCAL_VERSION="$(cat "${VERSION_FILE}" 2>/dev/null || true)"
    if [[ "${LOCAL_VERSION}" == "${REMOTE_VERSION}" ]]; then
        echo "${DEST_PATH} is already up to date (${REMOTE_VERSION})"
        exit 0
    fi
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

ARCHIVE_PATH="${TMP_DIR}/${EDITION_ID}.tar.gz"
if ! curl -fsSL --connect-timeout 10 --max-time 120 -u "${ACCOUNT_ID}:${LICENSE_KEY}" "${DOWNLOAD_URL}" -o "${ARCHIVE_PATH}"; then
    if [[ -s "${DEST_PATH}" ]]; then
        echo "Warning: failed to download latest ${EDITION_ID}; keeping existing ${DEST_PATH}" >&2
        exit 0
    fi
    if [[ "${ALLOW_MISSING}" == "1" ]]; then
        echo "Warning: failed to download ${EDITION_ID}; continuing without ${DEST_PATH}" >&2
        exit 0
    fi
    echo "Error: failed to download ${EDITION_ID} and no existing ${DEST_PATH} found" >&2
    exit 1
fi

tar -xzf "${ARCHIVE_PATH}" -C "${TMP_DIR}"

EXTRACTED_MMDB="$(find "${TMP_DIR}" -type f -name '*.mmdb' | head -n 1)"
if [[ -z "${EXTRACTED_MMDB}" ]]; then
    if [[ -s "${DEST_PATH}" ]]; then
        echo "Warning: no .mmdb file found in archive; keeping existing ${DEST_PATH}" >&2
        exit 0
    fi
    echo "Error: no .mmdb file found in downloaded archive" >&2
    exit 1
fi

mkdir -p "$(dirname "${DEST_PATH}")"
TMP_DEST="${DEST_PATH}.tmp.$$"
cp "${EXTRACTED_MMDB}" "${TMP_DEST}"
mv -f "${TMP_DEST}" "${DEST_PATH}"

if [[ -n "${REMOTE_VERSION}" ]]; then
    printf '%s' "${REMOTE_VERSION}" > "${VERSION_FILE}"
fi

echo "Updated ${DEST_PATH} ($(wc -c < "${DEST_PATH}") bytes)"
