#!/bin/sh
set -e
# Apply database migrations before serving. Safe to run on every start (no-op when current).
alembic upgrade head
exec "$@"
