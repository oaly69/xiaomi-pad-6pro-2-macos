#!/system/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Shared environment discovery, native binary GPT parser, bootctl/sgdisk adapters,
# and 7-gate safety verifier for Xiaomi Pad 6 Pro (liuqin, 8 GB / 128 GB, Tianma m81_36_02_0a).
#
# Strict rules:
# - Zero hardcoded _a/_b or sda35.
# - bootctl stdout is empty on android.hardware.boot@1.2: rc=0 true, rc=70 or rc=1 false, else HAL error.
# - sgdisk must ALWAYS use --print / --backup (never -p).
# - All byte/LBA math > 1 GiB uses awk (53-bit exact integers) to avoid 32-bit shell overflow.

# Prefer KernelSU's bundled BusyBox applets when MIUI 14 Toybox lacks awk or differs on gzip/od/head/stat flags.
if [ "${UNIXNU_DISABLE_KSU_BIN:-0}" != "1" ] && [ -d /data/adb/ksu/bin ]; then
  case ":$PATH:" in
    *:/data/adb/ksu/bin:*) ;;
    *) PATH="/data/adb/ksu/bin:$PATH"; export PATH ;;
  esac
fi
if [ "${UNIXNU_DISABLE_KSU_BIN:-0}" != "1" ] && [ -x /data/adb/ksu/bin/busybox ]; then
  UNIXNU_BUSYBOX="${UNIXNU_BUSYBOX:-/data/adb/ksu/bin/busybox}"
else
  UNIXNU_BUSYBOX="${UNIXNU_BUSYBOX:-}"
fi

ux_run_applet() {
  _applet="$1"
  shift
  if command -v "$_applet" >/dev/null 2>&1; then
    "$_applet" "$@"
  elif [ -n "$UNIXNU_BUSYBOX" ] && [ -x "$UNIXNU_BUSYBOX" ]; then
    "$UNIXNU_BUSYBOX" "$_applet" "$@"
  else
    echo "missing applet: $_applet" >&2
    return 127
  fi
}

ux_awk() { ux_run_applet awk "$@"; }
ux_gzip() { ux_run_applet gzip "$@"; }
ux_od() { ux_run_applet od "$@"; }
ux_head() { ux_run_applet head "$@"; }
ux_sha256sum() { ux_run_applet sha256sum "$@"; }
ux_stat() { ux_run_applet stat "$@"; }
ux_sync() { ux_run_applet sync "$@"; }

UNIXNU_MODDIR="${UNIXNU_MODDIR:-$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)}"
UNIXNU_STATE_DIR="${UNIXNU_DATA_ADB:-/data/adb/unixnu_companion}"
UNIXNU_META_DIR="${UNIXNU_METADATA_DIR:-/metadata/unixnu_dual_sys}"
UNIXNU_BY_NAME="${UNIXNU_BY_NAME:-/dev/block/by-name}"
UNIXNU_SYS_BLOCK="${UNIXNU_SYS_BLOCK:-/sys/class/block}"
UNIXNU_MOUNTS="${UNIXNU_MOUNTS:-/proc/mounts}"
UNIXNU_MEMINFO="${UNIXNU_MEMINFO:-/proc/meminfo}"
UNIXNU_CMDLINE="${UNIXNU_CMDLINE:-/proc/cmdline}"
UNIXNU_PANEL_INFO="${UNIXNU_PANEL_INFO:-/sys/class/mi_display/disp-DSI-0/panel_info}"
UNIXNU_FSTAB="${UNIXNU_FSTAB:-/vendor/etc/fstab.qcom}"
UNIXNU_BATTERY_DIR="${UNIXNU_BATTERY_DIR:-/sys/class/power_supply}"
UNIXNU_BACKUP_ROOT="${UNIXNU_BACKUP_ROOT:-/sdcard/UniXNU_Backup}"
UNIXNU_DATA_MOUNT="${UNIXNU_DATA_MOUNT:-/data}"
UNIXNU_META_MOUNT="${UNIXNU_META_MOUNT:-/metadata}"
UNIXNU_BOOTCTL="${UNIXNU_BOOTCTL:-bootctl}"
UNIXNU_SGDISK="${UNIXNU_SGDISK:-/system/bin/sgdisk}"
UNIXNU_BLOCKDEV="${UNIXNU_BLOCKDEV:-blockdev}"
UNIXNU_VDC="${UNIXNU_VDC:-vdc}"
UNIXNU_BSG_DEV="${UNIXNU_BSG_DEV:-/dev/bsg/ufs-bsg0}"
UNIXNU_REBOOT_CMD="${UNIXNU_REBOOT_CMD:-svc power reboot}"
UNIXNU_SECTOR_BYTES=4096
UNIXNU_ALIGN_BYTES=1048576
UNIXNU_HEAD_DIGEST_BYTES=8192
UNIXNU_BOOT_MAX_BYTES=201326592
UNIXNU_MIN_DATA_FREE_BEFORE_BYTES=55000000000
UNIXNU_MIN_ANDROID_FREE_AFTER_GIB=20
UNIXNU_MIN_META_FREE_BYTES=1048576
UNIXNU_MIN_BATTERY_PCT=50
UNIXNU_MIN_UNIXNU_GIB=32
UNIXNU_MAX_UNIXNU_GIB=50
UNIXNU_DEFAULT_UNIXNU_GIB=40
UNIXNU_REQUIRED_CHAIN="xbl xbl_config abl tz aop hyp devcfg keymaster uefisecapp shrm cpucp qupfw dtbo vendor_boot vbmeta"
UNIXNU_OPTIONAL_CHAIN="uefi aop_config"
UNIXNU_MANDATORY_BACKUPS="boot_a boot_b tz_a tz_b dtbo_a vendor_boot_a"
UNIXNU_EXTRA_BACKUPS="dtbo_b vendor_boot_b vbmeta_a vbmeta_b"
UNIXNU_PENDING_SHRINK="$UNIXNU_STATE_DIR/pending_shrink.json"
UNIXNU_ATTEMPTED_SHRINK="$UNIXNU_STATE_DIR/attempted_shrink.json"
UNIXNU_LAST_SHRINK_RESULT="$UNIXNU_STATE_DIR/last_shrink_result.json"
UNIXNU_LATEST_BACKUP="$UNIXNU_STATE_DIR/latest_backup.json"
UNIXNU_FLASH_STATE="$UNIXNU_STATE_DIR/installer_flash_state.json"

unixnu_find_f2fs_shrink() {
  if [ -n "${UNIXNU_F2FS_SHRINK:-}" ]; then
    [ -x "$UNIXNU_F2FS_SHRINK" ] && echo "$UNIXNU_F2FS_SHRINK"
    return 0
  fi
  if [ -x "$UNIXNU_MODDIR/bin/f2fs-shrink" ]; then
    echo "$UNIXNU_MODDIR/bin/f2fs-shrink"
  elif command -v f2fs-shrink >/dev/null 2>&1; then
    command -v f2fs-shrink
  fi
}

unixnu_json_str() {
  printf '%s' "$1" | awk '
    BEGIN { ORS="" }
    {
      gsub(/\\/, "\\\\")
      gsub(/"/, "\\\"")
      gsub(/\r/, "\\r")
      gsub(/\t/, "\\t")
      if (NR > 1) printf "\\n"
      printf "%s", $0
    }
  '
}

unixnu_prop() {
  _k="$1"
  if command -v getprop >/dev/null 2>&1; then
    getprop "$_k" 2>/dev/null
  fi
}

unixnu_get_device() {
  if [ -n "${UNIXNU_DEVICE_PROP:-}" ]; then
    printf '%s' "$UNIXNU_DEVICE_PROP"
    return 0
  fi
  _d="$(unixnu_prop ro.product.device)"
  [ -z "$_d" ] && _d="$(unixnu_prop ro.product.vendor.device)"
  printf '%s' "$_d"
}

unixnu_get_slot_prop() {
  if [ -n "${UNIXNU_SLOT_PROP:-}" ]; then
    printf '%s' "$UNIXNU_SLOT_PROP"
    return 0
  fi
  unixnu_prop ro.boot.slot_suffix
}

unixnu_get_panel() {
  _p=""
  if [ -r "$UNIXNU_PANEL_INFO" ]; then
    _p="$(cat "$UNIXNU_PANEL_INFO" 2>/dev/null)"
  fi
  if [ -z "$_p" ] && [ -r "$UNIXNU_CMDLINE" ]; then
    _p="$(tr '\0' ' ' < "$UNIXNU_CMDLINE" 2>/dev/null | grep -oE 'm81_[0-9a-z_]+' | head -n 1)"
  fi
  printf '%s' "$_p" | tr -d '\r\n'
}

unixnu_panel_status() {
  _panel="$(unixnu_get_panel)"
  case "$_panel" in
    *m81_36_02_0a*) echo "tianma_ok" ;;
    *m81_42_02_0b*) echo "csot_forbidden" ;;
    "") echo "missing" ;;
    *) echo "unknown" ;;
  esac
}

unixnu_memtotal_kb() {
  awk '/^MemTotal:/ { print $2; exit }' "$UNIXNU_MEMINFO" 2>/dev/null
}

unixnu_is_8gb_ram() {
  _kb="$(unixnu_memtotal_kb)"
  [ -n "$_kb" ] || return 1
  awk -v kb="$_kb" 'BEGIN { exit !(kb >= 6291456 && kb < 10485760) }'
}

unixnu_selinux_status() {
  if [ -n "${UNIXNU_SELINUX_STATUS:-}" ]; then
    printf '%s' "$UNIXNU_SELINUX_STATUS"
    return 0
  fi
  if command -v getenforce >/dev/null 2>&1; then
    getenforce 2>/dev/null
  else
    echo "Unknown"
  fi
}

unixnu_file_selinux_ctx() {
  _target="$1"
  if command -v ls >/dev/null 2>&1; then
    ls -Zd "$_target" 2>/dev/null | awk '{ print $1 }'
  fi
}

unixnu_mount_stat_bytes() {
  _mnt="$1"
  if command -v df >/dev/null 2>&1; then
    df -kP "$_mnt" 2>/dev/null | awk 'NR==2 { printf "%.0f %.0f %.0f\n", $2*1024, $3*1024, $4*1024 }'
  fi
}

unixnu_block_size_bytes() {
  _dev="$1"
  if [ -n "${UNIXNU_BLOCKDEV:-}" ] && command -v "$UNIXNU_BLOCKDEV" >/dev/null 2>&1; then
    "$UNIXNU_BLOCKDEV" --getsize64 "$_dev" 2>/dev/null && return 0
  fi
  if [ -f "$_dev" ]; then
    wc -c < "$_dev" | awk '{ print $1 }'
    return 0
  fi
  return 1
}

unixnu_battery_info() {
  # Prints: "<percent> <charging_bool> <status>"
  _cap=""
  _stat="Unknown"
  _online=0
  for _d in "$UNIXNU_BATTERY_DIR"/*; do
    [ -d "$_d" ] || continue
    _t="$(cat "$_d/type" 2>/dev/null)"
    case "$_t" in
      Battery)
        [ -r "$_d/capacity" ] && _cap="$(cat "$_d/capacity" 2>/dev/null | tr -d ' \r\n')"
        [ -r "$_d/status" ] && _stat="$(cat "$_d/status" 2>/dev/null | tr -d '\r\n')"
        ;;
      USB|USB_PD|Mains|AC|Wireless)
        if [ -r "$_d/online" ] && [ "$(cat "$_d/online" 2>/dev/null | tr -d ' \r\n')" = "1" ]; then
          _online=1
        fi
        ;;
    esac
  done
  _chg="false"
  if [ "$_stat" = "Charging" ] || [ "$_stat" = "Full" ] || [ "$_online" = "1" ]; then
    _chg="true"
  fi
  printf '%s %s %s\n' "${_cap:-}" "$_chg" "$_stat"
}

unixnu_check_battery_gate() {
  set -- $(unixnu_battery_info)
  _cap="${1:-}"
  _chg="${2:-false}"
  [ -n "$_cap" ] || return 1
  case "$_cap" in *[!0-9]*) return 1 ;; esac
  if [ "$_cap" -lt "$UNIXNU_MIN_BATTERY_PCT" ] && [ "$_chg" != "true" ]; then
    return 1
  fi
  return 0
}

# bootctl HAL wrapper: stdout is empty on android.hardware.boot@1.2.
# rc=0 => "true", rc=70 or rc=1 => "false", anything else => "error:<rc>".
unixnu_bootctl_bool_rc() {
  _rc="$1"
  if [ "$_rc" -eq 0 ]; then
    echo "true"
  elif [ "$_rc" -eq 70 ] || [ "$_rc" -eq 1 ]; then
    echo "false"
  else
    echo "error:$_rc"
  fi
}

unixnu_bootctl_current_slot() {
  if command -v "$UNIXNU_BOOTCTL" >/dev/null 2>&1; then
    _out="$("$UNIXNU_BOOTCTL" get-current-slot 2>/dev/null)"
    _rc=$?
    if [ "$_rc" -eq 0 ]; then
      case "$_out" in
        0|1) echo "$_out"; return 0 ;;
      esac
    fi
  fi
  _sfx="$(unixnu_get_slot_prop)"
  case "$_sfx" in
    _a) echo "0"; return 0 ;;
    _b) echo "1"; return 0 ;;
  esac
  return 1
}

unixnu_slot_suffix_from_idx() {
  case "$1" in
    0) echo "_a" ;;
    1) echo "_b" ;;
    *) return 1 ;;
  esac
}

unixnu_inactive_idx() {
  case "$1" in
    0) echo "1" ;;
    1) echo "0" ;;
    *) return 1 ;;
  esac
}

unixnu_bootctl_flag() {
  # Args: is-slot-bootable|is-slot-marked-successful <idx>
  # Prints: "<bool_or_error> <raw_rc>"
  _cmd="$1"
  _idx="$2"
  if ! command -v "$UNIXNU_BOOTCTL" >/dev/null 2>&1; then
    echo "missing -1"
    return 0
  fi
  "$UNIXNU_BOOTCTL" "$_cmd" "$_idx" >/dev/null 2>&1
  _rc=$?
  printf '%s %s\n' "$(unixnu_bootctl_bool_rc "$_rc")" "$_rc"
}

unixnu_bootctl_set_active_no_mark() {
  # Strict rule: NEVER call mark-boot-successful on the inactive slot!
  _idx="$1"
  case "$_idx" in 0|1) ;; *) echo "invalid slot index: $_idx" >&2; return 1 ;; esac
  command -v "$UNIXNU_BOOTCTL" >/dev/null 2>&1 || { echo "bootctl not found" >&2; return 127; }
  "$UNIXNU_BOOTCTL" set-active-boot-slot "$_idx"
}

unixnu_resolve_path() {
  _p="$1"
  if command -v readlink >/dev/null 2>&1; then
    readlink -f "$_p" 2>/dev/null || echo "$_p"
  else
    echo "$_p"
  fi
}

unixnu_part_path() {
  _name="$1"
  _link="$UNIXNU_BY_NAME/$_name"
  if [ -e "$_link" ] || [ -L "$_link" ]; then
    unixnu_resolve_path "$_link"
    return 0
  fi
  return 1
}

unixnu_parent_disk() {
  _part_path="$1"
  _base="$(basename -- "$_part_path")"
  if [ -n "${UNIXNU_PARENT_DISK_MAP:-}" ] && [ -r "$UNIXNU_PARENT_DISK_MAP" ]; then
    _mapped="$(awk -v k="$_base" '$1==k { print $2; exit }' "$UNIXNU_PARENT_DISK_MAP")"
    if [ -n "$_mapped" ]; then
      echo "$_mapped"
      return 0
    fi
  fi
  if [ -e "$UNIXNU_SYS_BLOCK/$_base" ]; then
    _sys_real="$(unixnu_resolve_path "$UNIXNU_SYS_BLOCK/$_base")"
    _parent_name="$(basename -- "$(dirname -- "$_sys_real")")"
    if [ -b "/dev/block/$_parent_name" ]; then
      echo "/dev/block/$_parent_name"
      return 0
    elif [ -e "/dev/$_parent_name" ]; then
      echo "/dev/$_parent_name"
      return 0
    fi
  fi
  return 1
}

unixnu_find_dm_for_raw() {
  _raw_path="$1"
  _raw_base="$(basename -- "$(unixnu_resolve_path "$_raw_path")")"
  for _dm in "$UNIXNU_SYS_BLOCK"/dm-*; do
    [ -d "$_dm/slaves" ] || continue
    _cnt=0
    _hit=""
    for _s in "$_dm/slaves"/*; do
      [ -e "$_s" ] || [ -L "$_s" ] || continue
      _cnt=$((_cnt + 1))
      _hit="$(basename -- "$_s")"
    done
    if [ "$_cnt" -eq 1 ] && [ "$_hit" = "$_raw_base" ]; then
      _dm_name="$(basename -- "$_dm")"
      if [ -e "/dev/block/$_dm_name" ]; then
        echo "/dev/block/$_dm_name"
      else
        echo "/dev/$_dm_name"
      fi
      return 0
    fi
  done
  if [ -r "$UNIXNU_MOUNTS" ]; then
    _mnt_dev="$(awk -v m="$UNIXNU_DATA_MOUNT" '$2==m { print $1; exit }' "$UNIXNU_MOUNTS")"
    case "$_mnt_dev" in
      *dm-*)
        _dm_name="$(basename -- "$(unixnu_resolve_path "$_mnt_dev")")"
        if [ -e "$UNIXNU_SYS_BLOCK/$_dm_name/slaves/$_raw_base" ] || [ -L "$UNIXNU_SYS_BLOCK/$_dm_name/slaves/$_raw_base" ]; then
          echo "$_mnt_dev"
          return 0
        fi
        ;;
    esac
  fi
  return 1
}

unixnu_read_le32_hex() {
  _path="$1"
  _off="$2"
  dd if="$_path" bs=1 skip="$_off" count=4 2>/dev/null | od -An -tx1 -v | awk '{ printf "%s%s%s%s\n", $4, $3, $2, $1 }'
}

unixnu_head_magic_hex() {
  _path="$1"
  _off="$2"
  _len="$3"
  dd if="$_path" bs=1 skip="$_off" count="$_len" 2>/dev/null | od -An -tx1 -v | tr -d ' \n'
}

unixnu_head_8k_sha256() {
  _path="$1"
  dd if="$_path" bs=4096 count=2 2>/dev/null | sha256sum | awk '{ print tolower($1) }'
}

# Native binary GPT reader (4096 B LBA, zero dependency on gdisk/parted/dmsetup).
# Prints: "<first_lba> <last_lba> <last_usable_lba> <flags_hex> <index>"
unixnu_gpt_find_part() {
  _disk="$1"
  _wanted="$2"
  if command -v python3 >/dev/null 2>&1; then
    python3 - "$_disk" "$_wanted" <<'PY'
import struct, sys
disk_path, wanted = sys.argv[1], sys.argv[2]
SECTOR = 4096
with open(disk_path, 'rb') as fh:
    fh.seek(SECTOR)
    hdr = fh.read(SECTOR)
    if len(hdr) < 92 or hdr[:8] != b'EFI PART':
        sys.exit(2)
    last_usable = struct.unpack_from('<Q', hdr, 48)[0]
    entries_lba = struct.unpack_from('<Q', hdr, 72)[0]
    count = struct.unpack_from('<I', hdr, 80)[0]
    size = struct.unpack_from('<I', hdr, 84)[0]
    fh.seek(entries_lba * SECTOR)
    table = fh.read(count * size)
for i in range(count):
    row = table[i * size:(i + 1) * size]
    if len(row) < 128 or row[:16] == bytes(16):
        continue
    name = row[56:128].decode('utf-16le').split('\0', 1)[0]
    if name == wanted:
        first, last, flags = struct.unpack_from('<QQQ', row, 32)
        print(f'{first} {last} {last_usable} 0x{flags:x} {i}')
        sys.exit(0)
sys.exit(1)
PY
    return $?
  fi
  # Pure POSIX fallback using dd + od + awk (works on stock MIUI 14 without python3)
  _sig="$(dd if="$_disk" bs=1 skip="$UNIXNU_SECTOR_BYTES" count=8 2>/dev/null | od -An -tx1 -v | tr -d ' \n')"
  [ "$_sig" = "4546492050415254" ] || return 2
  _hdr_hex="$(dd if="$_disk" bs=1 skip="$UNIXNU_SECTOR_BYTES" count=92 2>/dev/null | od -An -tu1 -v)"
  _meta="$(printf '%s\n' "$_hdr_hex" | awk '
    { for (i=1; i<=NF; i++) b[n++] = $i + 0 }
    function u32(o) { return b[o] + b[o+1]*256 + b[o+2]*65536 + b[o+3]*16777216 }
    function u64(o) { return u32(o) + u32(o+4)*4294967296 }
    END {
      printf "%.0f %.0f %.0f %.0f\n", u64(48), u64(72), u32(80), u32(84)
    }
  ')"
  set -- $_meta
  _last_usable="$1"
  _entries_lba="$2"
  _count="$3"
  _esize="$4"
  [ "$_esize" -ge 128 ] || return 2
  _bytes=$((_count * _esize))
  _skip_bytes="$(awk -v l="$_entries_lba" -v s="$UNIXNU_SECTOR_BYTES" 'BEGIN { printf "%.0f", l*s }')"
  _tbl_skip_lba="$_entries_lba"
  _tbl_cnt_lba="$(awk -v bytes="$_bytes" -v s="$UNIXNU_SECTOR_BYTES" 'BEGIN { printf "%.0f", int((bytes + s - 1) / s) }')"
  dd if="$_disk" bs="$UNIXNU_SECTOR_BYTES" skip="$_tbl_skip_lba" count="$_tbl_cnt_lba" 2>/dev/null | \
    od -An -tu1 -v | awk -v cnt="$_count" -v esz="$_esize" -v want="$_wanted" -v lu="$_last_usable" '
    { for (i=1; i<=NF; i++) b[n++] = $i + 0 }
    function u32(o) { return b[o] + b[o+1]*256 + b[o+2]*65536 + b[o+3]*16777216 }
    function u64(o) { return u32(o) + u32(o+4)*4294967296 }
    function name_at(off,   j, c, hi, s) {
      s = ""
      for (j=0; j<72; j+=2) {
        c = b[off+56+j]
        hi = b[off+56+j+1]
        if (c == 0 && hi == 0) break
        if (hi == 0 && c >= 32 && c < 127) s = s sprintf("%c", c)
        else s = s "?"
      }
      return s
    }
    END {
      for (idx=0; idx<cnt; idx++) {
        off = idx * esz
        nz = 0
        for (k=0; k<16; k++) if (b[off+k] != 0) nz = 1
        if (!nz) continue
        if (name_at(off) == want) {
          f = u64(off+32)
          l = u64(off+40)
          fl_lo = u32(off+48)
          fl_hi = u32(off+52)
          printf "%.0f %.0f %.0f 0x%x%08x %d\n", f, l, lu, fl_hi, fl_lo, idx
          found = 1
          exit 0
        }
      }
      exit 1
    }
  '
}

unixnu_part_non_blank() {
  _path="$1"
  _hex="$(unixnu_head_magic_hex "$_path" 0 4096)"
  [ -n "$_hex" ] || return 1
  _nz0="$(printf '%s' "$_hex" | tr -d '0')"
  _nff="$(printf '%s' "$_hex" | tr -d 'f')"
  [ -n "$_nz0" ] && [ -n "$_nff" ]
}

unixnu_check_part_magic() {
  _base="$1"
  _path="$2"
  case "$_base" in
    xbl|abl|tz)
      [ "$(unixnu_head_magic_hex "$_path" 0 4)" = "7f454c46" ]
      ;;
    vendor_boot)
      [ "$(unixnu_head_magic_hex "$_path" 0 8)" = "564e4452424f4f54" ]
      ;;
    vbmeta)
      [ "$(unixnu_head_magic_hex "$_path" 0 4)" = "41564230" ]
      ;;
    *)
      return 0
      ;;
  esac
}

unixnu_verify_boot_chain() {
  # Args: <suffix _a|_b>
  # Prints JSON object {"ok":bool,"missing":[...],"bad":[...],"optional_missing":[...],"checked":[...]}
  _sfx="$1"
  _missing=""
  _bad=""
  _checked=""
  _opt_missing=""
  _ok="true"
  for _base in $UNIXNU_REQUIRED_CHAIN; do
    _name="${_base}${_sfx}"
    _p="$(unixnu_part_path "$_name")" || {
      _missing="${_missing}${_missing:+,}\"${_name}\""
      _ok="false"
      continue
    }
    if ! unixnu_part_non_blank "$_p"; then
      _bad="${_bad}${_bad:+,}\"${_name}:blank\""
      _ok="false"
      continue
    fi
    if ! unixnu_check_part_magic "$_base" "$_p"; then
      _bad="${_bad}${_bad:+,}\"${_name}:magic\""
      _ok="false"
      continue
    fi
    _checked="${_checked}${_checked:+,}\"${_name}\""
  done
  for _base in $UNIXNU_OPTIONAL_CHAIN; do
    _name="${_base}${_sfx}"
    _p="$(unixnu_part_path "$_name")" || {
      _opt_missing="${_opt_missing}${_opt_missing:+,}\"${_name}\""
      continue
    }
    if ! unixnu_part_non_blank "$_p" || ! unixnu_check_part_magic "$_base" "$_p"; then
      _bad="${_bad}${_bad:+,}\"${_name}:invalid\""
      _ok="false"
    else
      _checked="${_checked}${_checked:+,}\"${_name}\""
    fi
  done
  printf '{"ok":%s,"checked":[%s],"missing":[%s],"bad":[%s],"optional_missing":[%s]}' \
    "$_ok" "$_checked" "$_missing" "$_bad" "$_opt_missing"
}

unixnu_verify_boot_header() {
  # Check Android boot image header magic ("ANDROID!") and sanity of file size.
  _img="$1"
  _max_bytes="$2"
  [ -f "$_img" ] || { echo "镜像文件不存在"; return 1; }
  _sz="$(wc -c < "$_img" | awk '{ print $1 }')"
  [ "$_sz" -ge 4096 ] || { echo "镜像体积过小（${_sz} B）"; return 1; }
  if [ "$_sz" -gt "$UNIXNU_BOOT_MAX_BYTES" ]; then
    echo "镜像体积 ${_sz} B 超过安全上限 ${UNIXNU_BOOT_MAX_BYTES} B"
    return 1
  fi
  if [ -n "$_max_bytes" ] && awk -v a="$_sz" -v b="$_max_bytes" 'BEGIN { exit !(a > b) }'; then
    echo "镜像体积 ${_sz} B 超过目标分区大小 ${_max_bytes} B"
    return 1
  fi
  _magic="$(unixnu_head_magic_hex "$_img" 0 8)"
  if [ "$_magic" != "414e44524f494421" ]; then
    echo "Android Boot Header 魔数错误（got=${_magic}, expected=ANDROID!）"
    return 1
  fi
  return 0
}

unixnu_backup_valid() {
  [ -f "$UNIXNU_LATEST_BACKUP" ] || return 1
  _dir="$(awk '
    {
      k = "\"backup_dir\":\""
      i = index($0, k)
      if (i > 0) {
        s = substr($0, i + length(k))
        j = index(s, "\"")
        if (j > 0) { print substr(s, 1, j - 1); exit }
      }
    }
  ' "$UNIXNU_LATEST_BACKUP")"
  [ -n "$_dir" ] && [ -d "$_dir" ] && [ -f "$_dir/SHA256SUMS" ] && [ -f "$_dir/backup-manifest.json" ] || return 1
  for _req in $UNIXNU_MANDATORY_BACKUPS; do
    [ -s "$_dir/${_req}.img" ] || return 1
  done
  return 0
}

unixnu_ota_hint() {
  _found="false"
  if command -v pm >/dev/null 2>&1; then
    if pm list packages -e 2>/dev/null | grep -q 'com\.android\.updater'; then
      _found="true"
    fi
  fi
  printf '%s' "$_found"
}

unixnu_fstab_summary() {
  _wk="false"
  _cp="false"
  _rs="false"
  if [ -r "$UNIXNU_FSTAB" ]; then
    _line="$(grep -E '[[:space:]]/data[[:space:]]+f2fs' "$UNIXNU_FSTAB" | head -n 1)"
    echo "$_line" | grep -q 'wrappedkey_v0' && _wk="true"
    echo "$_line" | grep -q 'checkpoint=fs' && _cp="true"
    echo "$_line" | grep -qE '(^|[[:space:],])resize($|[[:space:],])' && _rs="true"
  fi
  printf '{"wrappedkey_v0":%s,"checkpoint_fs":%s,"resize_flag":%s}' "$_wk" "$_cp" "$_rs"
}

unixnu_check_expected_sha() {
  _img="$1"
  _want="${2:-}"
  _actual="$(sha256sum "$_img" | awk '{ print tolower($1) }')"
  if [ -z "$_want" ]; then
    _sums="$(dirname -- "$_img")/SHA256SUMS"
    _base="$(basename -- "$_img")"
    if [ -r "$_sums" ]; then
      _want="$(awk -v f="$_base" '$2==f || $2=="*"f || $2=="./"f { print tolower($1); exit }' "$_sums")"
    fi
  fi
  _want="$(printf '%s' "$_want" | tr 'A-F' 'a-f' | tr -d ' \r\n')"
  [ -n "$_want" ] || { echo "未提供预期 SHA-256，且同目录缺少包含 $(basename -- "$_img") 的 SHA256SUMS"; return 1; }
  if [ "$_actual" != "$_want" ]; then
    echo "SHA-256 不匹配（expected=${_want}, actual=${_actual}）"
    return 1
  fi
  echo "$_actual"
  return 0
}

unixnu_collect_gate_errors() {
  # Args: <require_backup:0|1> <require_data_55gb:0|1>
  _req_bak="${1:-1}"
  _req_space="${2:-1}"
  _errs=""
  _dev="$(unixnu_get_device)"
  if [ "$_dev" != "liuqin" ]; then
    _errs="${_errs}${_errs:+; }机型不匹配：当前 '${_dev}'，仅允许 'liuqin'"
  fi
  _pstat="$(unixnu_panel_status)"
  case "$_pstat" in
    tianma_ok) ;;
    csot_forbidden) _errs="${_errs}${_errs:+; }检测到华星屏 m81_42_02_0b，严禁刷入天马专版（touch-fw=1）" ;;
    *) _errs="${_errs}${_errs:+; }未识别到天马屏 m81_36_02_0a（status=${_pstat}）" ;;
  esac
  if ! unixnu_is_8gb_ram; then
    _kb="$(unixnu_memtotal_kb)"
    _errs="${_errs}${_errs:+; }内存规格不匹配：MemTotal=${_kb:-unknown} kB（仅允许 8 GB 机型）"
  fi
  if [ "$_req_space" = "1" ]; then
    _df="$(unixnu_mount_stat_bytes "$UNIXNU_DATA_MOUNT")"
    _free="$(printf '%s\n' "$_df" | awk '{ print $3 }')"
    if [ -z "$_free" ] || awk -v f="$_free" -v m="$UNIXNU_MIN_DATA_FREE_BEFORE_BYTES" 'BEGIN { exit !(f < m) }'; then
      _errs="${_errs}${_errs:+; }/data 可用空间不足 55 GB（当前 ${_free:-0} B）"
    fi
  fi
  if ! unixnu_check_battery_gate; then
    _binfo="$(unixnu_battery_info)"
    _errs="${_errs}${_errs:+; }电量低于 50% 且未充电（或无法读取电量：${_binfo}）"
  fi
  if [ "$_req_bak" = "1" ] && ! unixnu_backup_valid; then
    _errs="${_errs}${_errs:+; }尚未完成有效的强制备份（请先在「强制备份」页完成备份）"
  fi
  printf '%s' "$_errs"
}
