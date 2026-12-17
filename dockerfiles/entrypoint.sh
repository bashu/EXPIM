#!/bin/bash

set -o errexit
set -o pipefail
set -o nounset

postgres_ready() {
python << END
import os, sys

import psycopg

try:
    psycopg.connect(os.environ.get("DATABASE_URL", "postgres://postgres@db:5432/postgres"))
except psycopg.OperationalError:
    sys.exit(-1)
sys.exit(0)

END
}
until postgres_ready; do
  >&2 echo "Waiting for PostgreSQL to become available..."
  sleep 1
done
>&2 echo "PostgreSQL is available"

exec "$@"
