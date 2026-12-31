#!/system/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Mode 2 early safe F2FS online shrink hook (runs once in post-fs-data).
#
# Strict safety invariants:
#   1. Disarm-Before-Run: atomically mv pending_shrink.json -> attempted_shrink.json + sync BEFORE any check or shrink.
#   2. Fail-Open: ANY error, missing binary, active OTA checkpoint, low battery, drifted first_lba, or non-zero
#      f2fs-shrink return code records diagnostics, emits NO receipt, does NOT switch boot slot, and exits 0.
#   3. Receipt emitted ONLY after f2fs-shrink returns 0 AND secondary probe confirms block_count * 4096 <= target bytes,
#      followed by sync + blockdev --flushbufs, compact 8 KiB SHA-256, and chcon u:object_r:metadata_file:s0.
#   4. Never calls mark-boot-successful on the inactive installer slot.

MODDIR="${0%/*}"
# shellcheck source=bin/unixnu-env.sh
. "$MODDIR/bin/unixnu-env.sh"
# shellcheck source=bin/unixnu-receipt.sh
. "$MODDIR/bin/unixnu-receipt.sh"

LOG_FILE="$UNIXNU_STATE_DIR/post-fs-data.log"
mkdir -p "$UNIXNU_STATE_DIR" 2>/dev/null || exit 0

log_msg() {
  echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] $*" >> "$LOG_FILE" 2>/dev/null || true
}

fail_open() {
  _rc="$1"
  _reason="$2"
  log_msg "FAIL-OPEN (rc=$_rc): $_reason"
  _stamp="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  printf '{"ok":false,"status":"fail_open","rc":%s,"reason":"%s","at":"%s","receipt_written":false,"slot_switched":false}\n' \
    "$_rc" "$(unixnu_json_str "$_reason")" "$_stamp" > "$UNIXNU_LAST_SHRINK_RESULT"
  sync
  exit 0
}

json_num_field() {
  _file="$1"
  _key="$2"
  awk -v k="\"${_key}\":" '
    {
      idx = index($0, k)
      if (idx > 0) {
        s = substr($0, idx + length(k))
        gsub(/^[[:space:]]+/, "", s)
        match(s, /^[0-9]+/)
        if (RLENGTH > 0) { print substr(s, 1, RLENGTH); exit }
      }
    }
  ' "$_file"
}

# Fast path: no pending shrink request.
[ -f "$UNIXNU_PENDING_SHRINK" ] || exit 0

# Step 1: DISARM-BEFORE-RUN — remove pending trigger before doing anything else.
mv -f "$UNIXNU_PENDING_SHRINK" "$UNIXNU_ATTEMPTED_SHRINK" || exit 0
sync
log_msg "disarmed pending_shrink.json -> attempted_shrink.json"

if [ "${UNIXNU_SIMULATE_CRASH_AFTER_DISARM:-0}" = "1" ]; then
  log_msg "simulated interruption right after disarm"
  exit 0
fi

# Parse pending job parameters.
TARGET_GIB="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" target_unixnu_gib)"
REQ_FIRST="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" userdata_first_lba)"
REQ_OLD_LAST="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" old_last_lba)"
REQ_NEW_LAST="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" new_last_lba)"
REQ_UX_FIRST="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" unixnu_first_lba)"
REQ_UX_LAST="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" unixnu_last_lba)"
TARGET_BYTES="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" target_userdata_bytes)"
TARGET_BLOCKS="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" target_f2fs_blocks)"
FREE_AFTER="$(json_num_field "$UNIXNU_ATTEMPTED_SHRINK" android_free_after_bytes)"

for _v in "$TARGET_GIB" "$REQ_FIRST" "$REQ_OLD_LAST" "$REQ_NEW_LAST" "$REQ_UX_FIRST" "$REQ_UX_LAST" "$TARGET_BYTES" "$TARGET_BLOCKS" "$FREE_AFTER"; do
  [ -n "$_v" ] || fail_open 2 "attempted_shrink.json 字段缺失或损坏"
done

# Step 2: Safety pre-checks (Fail-Open on every failure).
GATE_ERRS="$(unixnu_collect_gate_errors 1 0)"
[ -z "$GATE_ERRS" ] || fail_open 3 "硬件/电量/备份门禁未通过: $GATE_ERRS"

[ -f "$UNIXNU_FLASH_STATE" ] || fail_open 4 "未检测到已完成校验的 installer.img 刷写记录"

# Guard against active/uncommitted Android OTA checkpoint.
if command -v "$UNIXNU_VDC" >/dev/null 2>&1; then
  _cp_out="$("$UNIXNU_VDC" checkpoint needsCheckpoint 2>&1)"
  _cp_rc=$?
  log_msg "vdc checkpoint needsCheckpoint rc=$_cp_rc out=$_cp_out"
  if [ "$_cp_rc" -ne 0 ]; then
    fail_open "$_cp_rc" "vdc checkpoint 查询失败，保守放行进原安卓: $_cp_out"
  fi
  if printf '%s' "$_cp_out" | grep -qE '(^|[[:space:]])(1|true)($|[[:space:]])'; then
    fail_open 5 "检测到未提交的 OTA checkpoint 状态，跳过在线缩容"
  fi
fi

SHRINK_BIN="$(unixnu_find_f2fs_shrink)"
[ -n "$SHRINK_BIN" ] || fail_open 127 "未找到静态 aarch64 f2fs-shrink 二进制"

RAW_UD="$(unixnu_part_path userdata)" || fail_open 6 "未找到 /dev/block/by-name/userdata"
UD_DISK="$(unixnu_parent_disk "$RAW_UD")" || fail_open 6 "未找到 userdata 所属磁盘"
DM_UD="$(unixnu_find_dm_for_raw "$RAW_UD")" || fail_open 6 "未找到 userdata 对应的明文 dm-* 设备"

GPT_LINE="$(unixnu_gpt_find_part "$UD_DISK" userdata)" || fail_open 7 "无法读取 live GPT 中的 userdata"
set -- $GPT_LINE
LIVE_FIRST="$1"; LIVE_LAST="$2"; LIVE_LAST_USABLE="$3"
[ "$LIVE_FIRST" = "$REQ_FIRST" ] || fail_open 8 "userdata first_lba 已变动（req=$REQ_FIRST, live=$LIVE_FIRST）"
[ "$LIVE_LAST" = "$REQ_OLD_LAST" ] || fail_open 8 "userdata old_last_lba 已变动（req=$REQ_OLD_LAST, live=$LIVE_LAST）"

# Step 3: Probe real f2fs-shrink.c JSON ({"blocks":...,"available_blocks":...,"partition_bytes":...,"mapped":"..."}).
PRE_PROBE_OUT="$("$SHRINK_BIN" probe "$RAW_UD" 2>&1)"
PRE_PROBE_RC=$?
log_msg "pre-shrink probe rc=$PRE_PROBE_RC out=$PRE_PROBE_OUT"
[ "$PRE_PROBE_RC" -eq 0 ] || fail_open "$PRE_PROBE_RC" "缩容前 f2fs-shrink probe 失败: $PRE_PROBE_OUT"

OLD_BLOCKS="$(printf '%s\n' "$PRE_PROBE_OUT" | ux_awk 'match($0, /"blocks"[[:space:]]*:[[:space:]]*[0-9]+/) { s=substr($0,RSTART,RLENGTH); sub(/.*[^0-9]/,"",s); print s; exit }')"
PART_BYTES="$(printf '%s\n' "$PRE_PROBE_OUT" | ux_awk 'match($0, /"partition_bytes"[[:space:]]*:[[:space:]]*[0-9]+/) { s=substr($0,RSTART,RLENGTH); sub(/.*[^0-9]/,"",s); print s; exit }')"
[ -n "$OLD_BLOCKS" ] && [ -n "$PART_BYTES" ] || fail_open 9 "缩容前 probe JSON 缺少 blocks/partition_bytes: $PRE_PROBE_OUT"

# Step 4: Execute online F2FS shrink using exact UniXNU f2fs-shrink.c CLI contract with start/end timestamps.
START_TS="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
START_EPOCH="$(date '+%s' 2>/dev/null || echo 0)"
log_msg "shrink start=$START_TS cmd=$SHRINK_BIN shrink $RAW_UD $PART_BYTES $OLD_BLOCKS $TARGET_BLOCKS"
SHRINK_OUT="$("$SHRINK_BIN" shrink "$RAW_UD" "$PART_BYTES" "$OLD_BLOCKS" "$TARGET_BLOCKS" 2>&1)"
SHRINK_RC=$?
END_TS="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
END_EPOCH="$(date '+%s' 2>/dev/null || echo 0)"
ELAPSED_S="$(ux_awk -v a="$START_EPOCH" -v b="$END_EPOCH" 'BEGIN { print (b>=a ? b-a : 0) }')"
log_msg "shrink end=$END_TS elapsed=${ELAPSED_S}s rc=$SHRINK_RC out=$SHRINK_OUT"
[ "$SHRINK_RC" -eq 0 ] || fail_open "$SHRINK_RC" "f2fs-shrink shrink 失败 (start=$START_TS, end=$END_TS, elapsed=${ELAPSED_S}s): $SHRINK_OUT"

# Step 5: Secondary probe verification (blocks * 4096 <= target_userdata_bytes).
PROBE_OUT="$("$SHRINK_BIN" probe "$RAW_UD" 2>&1)"
PROBE_RC=$?
log_msg "post-shrink probe rc=$PROBE_RC out=$PROBE_OUT"
[ "$PROBE_RC" -eq 0 ] || fail_open "$PROBE_RC" "缩容后二次 probe 失败: $PROBE_OUT"

BLOCKS_AFTER="$(printf '%s\n' "$PROBE_OUT" | ux_awk 'match($0, /"blocks"[[:space:]]*:[[:space:]]*[0-9]+/) { s=substr($0,RSTART,RLENGTH); sub(/.*[^0-9]/,"",s); print s; exit }')"
[ -n "$BLOCKS_AFTER" ] || fail_open 9 "二次 probe 未返回 blocks 字段: $PROBE_OUT"

if ux_awk -v b="$BLOCKS_AFTER" -v t="$TARGET_BYTES" 'BEGIN { exit !(b * 4096 > t) }'; then
  fail_open 10 "二次 probe 验证失败：blocks=${BLOCKS_AFTER} 超出目标容量 ${TARGET_BYTES} B"
fi

# Step 6: Flush buffers and compute compact 8 KiB raw userdata head SHA-256.
ux_sync
if command -v "$UNIXNU_BLOCKDEV" >/dev/null 2>&1; then
  "$UNIXNU_BLOCKDEV" --flushbufs "$DM_UD" >/dev/null 2>&1 || true
  "$UNIXNU_BLOCKDEV" --flushbufs "$RAW_UD" >/dev/null 2>&1 || true
fi
ux_sync

HEAD_SHA="$(unixnu_head_8k_sha256 "$RAW_UD")"
[ "${#HEAD_SHA}" -eq 64 ] || fail_open 11 "无法计算裸 userdata 前 8 KiB SHA-256"

# Step 7: Emit canonical Mode 2 shrink_receipt.json atomically and set SELinux label.
RECEIPT_JSON="$(unixnu_make_receipt_json \
  "$REQ_FIRST" "$REQ_OLD_LAST" "$REQ_NEW_LAST" "$TARGET_GIB" \
  "$REQ_UX_FIRST" "$REQ_UX_LAST" "$BLOCKS_AFTER" "$FREE_AFTER" "$HEAD_SHA")" \
  || fail_open 12 "生成 shrink_receipt.json 失败"

RECEIPT_FILE="$UNIXNU_META_DIR/shrink_receipt.json"
unixnu_write_receipt_atomic "$RECEIPT_FILE" "$RECEIPT_JSON" || fail_open 13 "写入 $RECEIPT_FILE 失败"
log_msg "wrote verified receipt to $RECEIPT_FILE (blocks_after=$BLOCKS_AFTER)"

# Step 8: Short-timeout HAL readiness check before switching slot (NEVER mark-boot-successful).
# If boot HAL is not yet ready in post-fs-data or fails, KEEP the verified Receipt and boot cleanly into MIUI 14
# so the user can tap "重启进入 macOS / 安装器" in WebUI manually.
manual_switch_notice() {
  _rc="$1"
  _msg="$2"
  log_msg "RECEIPT PRESERVED (manual switch required, rc=$_rc): $_msg"
  _stamp="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  printf '{"ok":true,"status":"receipt_ready_manual_switch","rc":%s,"blocks_after":%s,"receipt_path":"%s","shrink_start":"%s","shrink_end":"%s","elapsed_sec":%s,"slot_switched":false,"message":"%s","at":"%s"}\n' \
    "$_rc" "$BLOCKS_AFTER" "$(unixnu_json_str "$RECEIPT_FILE")" "$START_TS" "$END_TS" "$ELAPSED_S" \
    "$(unixnu_json_str "$_msg")" "$_stamp" > "$UNIXNU_LAST_SHRINK_RESULT"
  ux_sync
  exit 0
}

run_with_short_timeout() {
  _secs="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then
    timeout "$_secs" "$@"
  else
    "$@"
  fi
}

command -v "$UNIXNU_BOOTCTL" >/dev/null 2>&1 || manual_switch_notice 127 "缩容校验凭证已保存，但 bootctl 不可用；请进入桌面后在 WebUI 手动切槽重启"
_probe_slot="$(run_with_short_timeout 5 "$UNIXNU_BOOTCTL" get-current-slot 2>&1)"
_probe_rc=$?
case "$_probe_slot" in
  0|1) [ "$_probe_rc" -eq 0 ] || manual_switch_notice "$_probe_rc" "缩容校验凭证已保存，但 boot HAL 暂未就绪；请进入桌面后在 WebUI 手动切槽重启" ;;
  *) manual_switch_notice "${_probe_rc:-1}" "缩容校验凭证已保存，但 boot HAL 响应异常（${_probe_slot}）；请进入桌面后在 WebUI 手动切槽重启" ;;
esac
CUR_IDX="$_probe_slot"
INACTIVE_IDX="$(unixnu_inactive_idx "$CUR_IDX")"
INACTIVE_SFX="$(unixnu_slot_suffix_from_idx "$INACTIVE_IDX")"
if ! run_with_short_timeout 5 "$UNIXNU_BOOTCTL" set-active-boot-slot "$INACTIVE_IDX" >/dev/null 2>&1; then
  manual_switch_notice 15 "缩容校验凭证已保存，但 bootctl set-active-boot-slot ${INACTIVE_IDX} 失败或超时；请进入桌面后在 WebUI 手动切槽重启"
fi

STAMP="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
printf '{"ok":true,"status":"receipt_ready","blocks_after":%s,"receipt_path":"%s","shrink_start":"%s","shrink_end":"%s","elapsed_sec":%s,"switched_to":"boot%s","marked_successful":false,"at":"%s"}\n' \
  "$BLOCKS_AFTER" "$(unixnu_json_str "$RECEIPT_FILE")" "$START_TS" "$END_TS" "$ELAPSED_S" "$INACTIVE_SFX" "$STAMP" > "$UNIXNU_LAST_SHRINK_RESULT"
ux_sync

if [ "${UNIXNU_NO_REBOOT:-0}" != "1" ]; then
  $UNIXNU_REBOOT_CMD
fi
exit 0
