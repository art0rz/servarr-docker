#!/bin/sh
set -u

interval="${MEDIA_AUDIT_INTERVAL_SECONDS:-900}"
minimum_age="${MEDIA_AUDIT_MINIMUM_AGE_HOURS:-24}"
prune="${MEDIA_AUDIT_PRUNE:-true}"

case "$interval" in
    ''|*[!0-9]*) echo "MEDIA_AUDIT_INTERVAL_SECONDS must be an integer" >&2; exit 2 ;;
esac
if [ "$interval" -lt 60 ]; then
    echo "MEDIA_AUDIT_INTERVAL_SECONDS must be at least 60" >&2
    exit 2
fi

if [ "${USE_VPN:-true}" = "true" ]; then
    export QBIT_HOST="${QBIT_HOST:-gluetun}"
else
    export QBIT_HOST="${QBIT_HOST:-qbittorrent}"
fi

while true; do
    echo "$(date -Iseconds) running cross-seed media audit"
    if [ "$prune" = "true" ]; then
        python -m servarr_bootstrap --non-interactive media-audit \
            --minimum-age-hours "$minimum_age" --prune-cross-seed --force || true
    else
        python -m servarr_bootstrap --non-interactive media-audit \
            --minimum-age-hours "$minimum_age" || true
    fi
    sleep "$interval"
done
