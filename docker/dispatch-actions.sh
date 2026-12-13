#!/usr/bin/env bash
#
# Start the weekly GitHub Actions bulletin run from this machine's cron.
#
# Actions' own `schedule:` trigger fired up to 8 hours late and, on
# 2026-12-12, not at all. A workflow_dispatch starts within seconds, so the
# run's start time is set here instead (DISPATCH_SCHEDULE, local time).
#
# Waits for an in-progress worker run first (same lock as run-worker.sh), so
# the three local parishes are in Notion before Actions rebuilds the export.
#
#   docker exec bulletin-worker dispatch-actions.sh     # trigger by hand

set -uo pipefail

BIN_DIR="${BIN_DIR:-$(cd "$(dirname "$0")" && pwd)}"
APP_DIR="${APP_DIR:-/app}"
ENV_SNAPSHOT="${ENV_SNAPSHOT:-/var/lib/bulletin-worker/env}"
if [ -f "$ENV_SNAPSHOT" ]; then
    set -a; . "$ENV_SNAPSHOT"; set +a
fi

LOG_DIR="${LOG_DIR:-/logs}"
mkdir -p "$LOG_DIR"
DISPATCH_LOG="$LOG_DIR/dispatch.log"
log() { echo "$(date -Is) $*" | tee -a "$DISPATCH_LOG"; }

# Up to an hour: a worker run takes minutes, so a longer wait means it is
# stuck, and the other ~150 parishes should not wait on it.
exec 9>"$LOG_DIR/.lock"
if ! flock -w 3600 9; then
    log "WARNING: worker still holds the lock after 60 min; dispatching anyway"
fi
flock -u 9

if python3 "$APP_DIR/utils/dispatch_actions.py" 2>&1 | tee -a "$DISPATCH_LOG"; then
    rc=0
else
    rc=${PIPESTATUS[0]}
    log "dispatch FAILED (exit $rc) - the Actions run was NOT started; the freshness watcher will flag it, or run: docker exec bulletin-worker dispatch-actions.sh"
fi
exit "$rc"
