#!/usr/bin/env bash
# Local throwaway Postgres 17 for schema tests (mirrors the CI service container).
# Usage: scripts/test_db.sh start|stop   then: export PACKCHECK_TEST_DB_URL=postgresql://postgres@localhost:54329/postgres
set -euo pipefail
PG_BIN="${PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}"
DIR="$(cd "$(dirname "$0")/.." && pwd)/data/.pgtest"
PORT=54329
case "${1:-}" in
  start)
    [[ -d "$DIR" ]] || "$PG_BIN/initdb" -D "$DIR" -U postgres --auth=trust >/dev/null
    "$PG_BIN/pg_ctl" -D "$DIR" -l "$DIR/server.log" -o "-p $PORT -k /tmp" -w start >/dev/null
    echo "export PACKCHECK_TEST_DB_URL=postgresql://postgres@localhost:$PORT/postgres" ;;
  stop)
    "$PG_BIN/pg_ctl" -D "$DIR" -m fast stop >/dev/null && echo "stopped" ;;
  *) echo "usage: $0 start|stop" >&2; exit 2 ;;
esac
