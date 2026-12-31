#!/system/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Late-start service hook: records boot health and clears nothing destructive.
MODDIR="${0%/*}"
STATE_DIR="${UNIXNU_DATA_ADB:-/data/adb/unixnu_companion}"
LOG_FILE="$STATE_DIR/service.log"
mkdir -p "$STATE_DIR" 2>/dev/null || true

# shellcheck source=bin/unixnu-env.sh
. "$MODDIR/bin/unixnu-env.sh"

{
  echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] service.sh start"
  echo "  device=$(unixnu_get_device) panel=$(unixnu_get_panel) slot_suffix=$(unixnu_get_slot_prop)"
  if [ -f "$STATE_DIR/last_shrink_result.json" ]; then
    echo "  last_shrink=$(cat "$STATE_DIR/last_shrink_result.json")"
  fi
  if [ -f "$STATE_DIR/attempted_shrink.json" ] && [ ! -f "$STATE_DIR/last_shrink_result.json" ]; then
    echo "  warn: attempted_shrink.json exists without last_shrink_result.json (interrupted early boot)"
  fi
} >>"$LOG_FILE" 2>&1
exit 0
