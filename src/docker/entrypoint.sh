#!/bin/sh
# =============================================================================
# Container entrypoint: wait for PostgreSQL, bootstrap schema, start the API.
#
# The wait loop matters because `depends_on: service_healthy` only guarantees
# ordering in compose - under Kubernetes or a plain `docker run` the database
# may still be accepting its first connections when we start.
# =============================================================================
set -e

ATTEMPTS="${DB_WAIT_ATTEMPTS:-30}"
SLEEP_SECONDS="${DB_WAIT_SECONDS:-2}"

echo "waiting for database (max ${ATTEMPTS} attempts)..."
attempt=1
until python src/scripts/migrate.py; do
    if [ "$attempt" -ge "$ATTEMPTS" ]; then
        echo "database not ready after ${ATTEMPTS} attempts" >&2
        exit 1
    fi
    echo "  attempt ${attempt}/${ATTEMPTS} failed; retrying in ${SLEEP_SECONDS}s"
    attempt=$((attempt + 1))
    sleep "$SLEEP_SECONDS"
done

echo "schema ready - starting api"
exec python -m api.main
