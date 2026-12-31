#!/system/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# KernelSU WebUI backend controller for Xiaomi Pad 6 Pro (liuqin, 8 GB / 128 GB, Tianma).
# Emits structured JSON on stdout for every command. Never hardcodes _a/_b or sda35.

set -u
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
# shellcheck source=unixnu-env.sh
. "$SCRIPT_DIR/unixnu-env.sh"
# shellcheck source=unixnu-receipt.sh
. "$SCRIPT_DIR/unixnu-receipt.sh"

mkdir -p "$UNIXNU_STATE_DIR" 2>/dev/null || true

json_fail() {
  _msg="$(unixnu_json_str "$1")"
  printf '{"ok":false,"error":"%s"}\n' "$_msg"
  exit 1
}

cmd_preflight() {
  _dev="$(unixnu_get_device)"
  _panel="$(unixnu_get_panel)"
  _pstat="$(unixnu_panel_status)"
  _mem_kb="$(unixnu_memtotal_kb)"
  _is8gb="false"
  unixnu_is_8gb_ram && _is8gb="true"
  _selinux="$(unixnu_selinux_status)"
  _meta_ctx="$(unixnu_file_selinux_ctx "$UNIXNU_META_MOUNT")"

  _data_df="$(unixnu_mount_stat_bytes "$UNIXNU_DATA_MOUNT")"
  _data_total="$(printf '%s\n' "$_data_df" | awk '{ print ($1!=""?$1:0) }')"
  _data_used="$(printf '%s\n' "$_data_df" | awk '{ print ($2!=""?$2:0) }')"
  _data_free="$(printf '%s\n' "$_data_df" | awk '{ print ($3!=""?$3:0) }')"

  _meta_df="$(unixnu_mount_stat_bytes "$UNIXNU_META_MOUNT")"
  _meta_free="$(printf '%s\n' "$_meta_df" | awk '{ print ($3!=""?$3:0) }')"

  set -- $(unixnu_battery_info)
  _bat_pct="${1:-}"
  _bat_chg="${2:-false}"
  _bat_stat="${3:-Unknown}"

  _cur_idx="$(unixnu_bootctl_current_slot 2>/dev/null || echo "")"
  _active_sfx=""
  _inactive_idx=""
  _inactive_sfx=""
  _a_boot="missing -1"; _a_succ="missing -1"
  _b_boot="missing -1"; _b_succ="missing -1"
  _boot_inactive_dev=""; _boot_inactive_bytes=0
  _chain_json='{"ok":false,"checked":[],"missing":[],"bad":[],"optional_missing":[]}'
  if [ -n "$_cur_idx" ]; then
    _active_sfx="$(unixnu_slot_suffix_from_idx "$_cur_idx")"
    _inactive_idx="$(unixnu_inactive_idx "$_cur_idx")"
    _inactive_sfx="$(unixnu_slot_suffix_from_idx "$_inactive_idx")"
    _a_boot="$(unixnu_bootctl_flag is-slot-bootable 0)"
    _a_succ="$(unixnu_bootctl_flag is-slot-marked-successful 0)"
    _b_boot="$(unixnu_bootctl_flag is-slot-bootable 1)"
    _b_succ="$(unixnu_bootctl_flag is-slot-marked-successful 1)"
    _boot_inactive_dev="$(unixnu_part_path "boot${_inactive_sfx}" 2>/dev/null || echo "")"
    [ -n "$_boot_inactive_dev" ] && _boot_inactive_bytes="$(unixnu_block_size_bytes "$_boot_inactive_dev" 2>/dev/null || echo 0)"
    _chain_json="$(unixnu_verify_boot_chain "$_inactive_sfx")"
  fi

  _raw_ud="$(unixnu_part_path userdata 2>/dev/null || echo "")"
  _dm_ud=""
  _raw_magic=""
  _dm_magic=""
  _ud_disk=""
  _ud_first=0; _ud_last=0; _last_usable=0
  if [ -n "$_raw_ud" ]; then
    _raw_magic="$(unixnu_read_le32_hex "$_raw_ud" 1024 2>/dev/null || echo "")"
    _dm_ud="$(unixnu_find_dm_for_raw "$_raw_ud" 2>/dev/null || echo "")"
    [ -n "$_dm_ud" ] && _dm_magic="$(unixnu_read_le32_hex "$_dm_ud" 1024 2>/dev/null || echo "")"
    _ud_disk="$(unixnu_parent_disk "$_raw_ud" 2>/dev/null || echo "")"
    if [ -n "$_ud_disk" ]; then
      _gpt="$(unixnu_gpt_find_part "$_ud_disk" userdata 2>/dev/null || echo "")"
      if [ -n "$_gpt" ]; then
        set -- $_gpt
        _ud_first="${1:-0}"; _ud_last="${2:-0}"; _last_usable="${3:-0}"
      fi
    fi
  fi

  _fstab_json="$(unixnu_fstab_summary)"
  _ota_enabled="$(unixnu_ota_hint)"
  _shrink_bin="$(unixnu_find_f2fs_shrink)"
  _shrink_present="false"
  [ -n "$_shrink_bin" ] && _shrink_present="true"
  _bak_ok="false"
  unixnu_backup_valid && _bak_ok="true"
  _bak_info="{}"
  [ -f "$UNIXNU_LATEST_BACKUP" ] && _bak_info="$(cat "$UNIXNU_LATEST_BACKUP")"
  _flash_info="null"
  [ -f "$UNIXNU_FLASH_STATE" ] && _flash_info="$(cat "$UNIXNU_FLASH_STATE")"
  _pending_info="null"
  [ -f "$UNIXNU_PENDING_SHRINK" ] && _pending_info="$(cat "$UNIXNU_PENDING_SHRINK")"
  _last_shrink="null"
  [ -f "$UNIXNU_LAST_SHRINK_RESULT" ] && _last_shrink="$(cat "$UNIXNU_LAST_SHRINK_RESULT")"
  _gate_errs="$(unixnu_collect_gate_errors 0 1)"

  _a_boot_st="$(printf '%s\n' "$_a_boot" | awk '{ print $1 }')"
  _a_boot_rc="$(printf '%s\n' "$_a_boot" | awk '{ print $2 }')"
  _a_succ_st="$(printf '%s\n' "$_a_succ" | awk '{ print $1 }')"
  _a_succ_rc="$(printf '%s\n' "$_a_succ" | awk '{ print $2 }')"
  _b_boot_st="$(printf '%s\n' "$_b_boot" | awk '{ print $1 }')"
  _b_boot_rc="$(printf '%s\n' "$_b_boot" | awk '{ print $2 }')"
  _b_succ_st="$(printf '%s\n' "$_b_succ" | awk '{ print $1 }')"
  _b_succ_rc="$(printf '%s\n' "$_b_succ" | awk '{ print $2 }')"

  printf '{'
  printf '"ok":true,'
  printf '"device":"%s",' "$(unixnu_json_str "$_dev")"
  printf '"panel":"%s","panel_status":"%s","touch_fw_expected":1,' "$(unixnu_json_str "$_panel")" "$(unixnu_json_str "$_pstat")"
  printf '"mem_total_kb":%s,"is_8gb_ram":%s,' "${_mem_kb:-0}" "$_is8gb"
  printf '"selinux":"%s","metadata_selinux":"%s",' "$(unixnu_json_str "$_selinux")" "$(unixnu_json_str "$_meta_ctx")"
  printf '"data":{"total_bytes":%s,"used_bytes":%s,"free_bytes":%s},' "$_data_total" "$_data_used" "$_data_free"
  printf '"metadata_free_bytes":%s,' "$_meta_free"
  printf '"battery":{"percent":%s,"charging":%s,"status":"%s"},' "${_bat_pct:-null}" "$_bat_chg" "$(unixnu_json_str "$_bat_stat")"
  printf '"slots":{"current_idx":%s,"active_suffix":"%s","inactive_idx":%s,"inactive_suffix":"%s",' \
    "${_cur_idx:-null}" "$(unixnu_json_str "$_active_sfx")" "${_inactive_idx:-null}" "$(unixnu_json_str "$_inactive_sfx")"
  printf '"slot0":{"bootable":"%s","bootable_rc":%s,"successful":"%s","successful_rc":%s},' "$_a_boot_st" "$_a_boot_rc" "$_a_succ_st" "$_a_succ_rc"
  printf '"slot1":{"bootable":"%s","bootable_rc":%s,"successful":"%s","successful_rc":%s},' "$_b_boot_st" "$_b_boot_rc" "$_b_succ_st" "$_b_succ_rc"
  printf '"inactive_boot_dev":"%s","inactive_boot_bytes":%s,"max_boot_bytes":%s},' \
    "$(unixnu_json_str "$_boot_inactive_dev")" "$_boot_inactive_bytes" "$UNIXNU_BOOT_MAX_BYTES"
  printf '"inactive_boot_chain":%s,' "$_chain_json"
  printf '"userdata":{"raw_dev":"%s","dm_dev":"%s","disk":"%s","raw_magic":"%s","dm_magic":"%s","first_lba":%s,"last_lba":%s,"last_usable_lba":%s},' \
    "$(unixnu_json_str "$_raw_ud")" "$(unixnu_json_str "$_dm_ud")" "$(unixnu_json_str "$_ud_disk")" \
    "$(unixnu_json_str "$_raw_magic")" "$(unixnu_json_str "$_dm_magic")" "$_ud_first" "$_ud_last" "$_last_usable"
  printf '"fstab":%s,' "$_fstab_json"
  printf '"ota_updater_enabled":%s,' "$_ota_enabled"
  printf '"f2fs_shrink_present":%s,"f2fs_shrink_path":"%s",' "$_shrink_present" "$(unixnu_json_str "$_shrink_bin")"
  printf '"backup_valid":%s,"latest_backup":%s,' "$_bak_ok" "$_bak_info"
  printf '"flash_state":%s,"pending_shrink":%s,"last_shrink_result":%s,' "$_flash_info" "$_pending_info" "$_last_shrink"
  printf '"gate_errors":"%s"' "$(unixnu_json_str "$_gate_errs")"
  printf '}\n'
}

cmd_probe_f2fs() {
  _bin="$(unixnu_find_f2fs_shrink)"
  [ -n "$_bin" ] || json_fail "未内置静态 aarch64 f2fs-shrink 二进制（零写入探测已跳过，请待阶段 5 CI 构建注入后重试）"
  _raw_ud="$(unixnu_part_path userdata 2>/dev/null || echo "")"
  [ -n "$_raw_ud" ] || json_fail "未找到 /dev/block/by-name/userdata"
  _dm_ud="$(unixnu_find_dm_for_raw "$_raw_ud" 2>/dev/null || echo "")"
  _out="$("$_bin" probe "$_raw_ud" 2>&1)"
  _rc=$?
  if [ "$_rc" -ne 0 ]; then
    json_fail "f2fs-shrink probe 失败 (rc=$_rc): $_out"
  fi
  printf '{"ok":true,"read_only":true,"raw_dev":"%s","dm_dev":"%s","output":"%s"}\n' \
    "$(unixnu_json_str "$_raw_ud")" "$(unixnu_json_str "$_dm_ud")" "$(unixnu_json_str "$_out")"
}

cmd_probe_bootlun() {
  _found=""
  for _p in /sys/devices/platform/soc/*ufshc*/attributes/boot_lun_enabled /sys/bus/platform/drivers/ufshcd-qcom/*/attributes/boot_lun_enabled; do
    if [ -r "$_p" ]; then
      _val="$(cat "$_p" 2>/dev/null | tr -d ' \r\n')"
      _found="${_p}=${_val}"
      break
    fi
  done
  _xbl_a="$(unixnu_part_path xbl_a 2>/dev/null || echo "")"
  _xbl_b="$(unixnu_part_path xbl_b 2>/dev/null || echo "")"
  _disk_a=""; [ -n "$_xbl_a" ] && _disk_a="$(unixnu_parent_disk "$_xbl_a" 2>/dev/null || echo "")"
  _disk_b=""; [ -n "$_xbl_b" ] && _disk_b="$(unixnu_parent_disk "$_xbl_b" 2>/dev/null || echo "")"
  if [ -n "$_found" ]; then
    printf '{"ok":true,"read_only":true,"source":"sysfs","boot_lun":"%s","xbl_a_disk":"%s","xbl_b_disk":"%s"}\n' \
      "$(unixnu_json_str "$_found")" "$(unixnu_json_str "$_disk_a")" "$(unixnu_json_str "$_disk_b")"
    return 0
  fi
  if [ -f "$SCRIPT_DIR/slot_switch.py" ] && command -v python3 >/dev/null 2>&1 && [ -e "$UNIXNU_BSG_DEV" ]; then
    _out="$(python3 "$SCRIPT_DIR/slot_switch.py" --read-boot-lun --bsg-dev "$UNIXNU_BSG_DEV" 2>&1)"
    _rc=$?
    if [ "$_rc" -eq 0 ]; then
      printf '{"ok":true,"read_only":true,"source":"ufs-bsg","xbl_a_disk":"%s","xbl_b_disk":"%s","detail":"%s"}\n' \
        "$(unixnu_json_str "$_disk_a")" "$(unixnu_json_str "$_disk_b")" "$(unixnu_json_str "$_out")"
      return 0
    fi
    json_fail "UFS bBootLunEn 只读检测失败（未执行任何写入）: $_out"
  fi
  json_fail "当前内核未暴露 boot_lun_enabled sysfs，且无可用只读 BSG 探测通道（${UNIXNU_BSG_DEV} / python3），已安全返回零写入（xbl_a=${_disk_a:-unknown}, xbl_b=${_disk_b:-unknown}）"
}

cmd_backup() {
  _stamp="$(date -u '+%Y%m%dT%H%M%SZ')"
  _dir="$UNIXNU_BACKUP_ROOT/$_stamp"
  mkdir -p "$_dir" || json_fail "无法创建备份目录: $_dir"
  _sums="$_dir/SHA256SUMS"
  : > "$_sums"
  _saved=""

  for _name in $UNIXNU_MANDATORY_BACKUPS; do
    _src="$(unixnu_part_path "$_name")" || json_fail "必选备份分区缺失: $_name"
    _dst="$_dir/${_name}.img"
    dd if="$_src" of="$_dst" bs=1048576 2>/dev/null || json_fail "备份失败: $_name"
    [ -s "$_dst" ] || json_fail "备份结果为空文件: $_name"
    _h="$(sha256sum "$_dst" | awk '{ print tolower($1) }')"
    printf '%s  %s.img\n' "$_h" "$_name" >> "$_sums"
    _saved="${_saved}${_saved:+,}\"${_name}.img\""
  done

  for _name in $UNIXNU_EXTRA_BACKUPS; do
    _src="$(unixnu_part_path "$_name" 2>/dev/null || echo "")"
    [ -n "$_src" ] || continue
    _dst="$_dir/${_name}.img"
    if dd if="$_src" of="$_dst" bs=1048576 2>/dev/null && [ -s "$_dst" ]; then
      _h="$(sha256sum "$_dst" | awk '{ print tolower($1) }')"
      printf '%s  %s.img\n' "$_h" "$_name" >> "$_sums"
      _saved="${_saved}${_saved:+,}\"${_name}.img\""
    fi
  done

  # Backup sda..sdf head/tail 1 MiB GPT regions + sgdisk --print / --backup (NEVER -p).
  for _lun in sda sdb sdc sdd sde sdf; do
    _dev="/dev/block/$_lun"
    [ -e "$_dev" ] || _dev="/dev/$_lun"
    [ -e "$_dev" ] || continue
    _sz="$(unixnu_block_size_bytes "$_dev" 2>/dev/null || echo 0)"
    [ "$_sz" -ge 2097152 ] 2>/dev/null || continue
    dd if="$_dev" of="$_dir/gpt_${_lun}_head_1m.bin" bs=1048576 count=1 2>/dev/null || continue
    if awk -v sz="$_sz" 'BEGIN { exit !(sz % 1048576 == 0) }'; then
      _tail_skip_mb="$(awk -v sz="$_sz" 'BEGIN { printf "%.0f", (sz / 1048576) - 1 }')"
      dd if="$_dev" of="$_dir/gpt_${_lun}_tail_1m.bin" bs=1048576 skip="$_tail_skip_mb" count=1 2>/dev/null || true
    else
      _tail_skip_4k="$(awk -v sz="$_sz" 'BEGIN { printf "%.0f", int((sz - 1048576) / 4096) }')"
      dd if="$_dev" of="$_dir/gpt_${_lun}_tail_1m.bin" bs=4096 skip="$_tail_skip_4k" count=256 2>/dev/null || true
    fi
    for _bin_f in "gpt_${_lun}_head_1m.bin" "gpt_${_lun}_tail_1m.bin"; do
      if [ -s "$_dir/$_bin_f" ]; then
        _h="$(sha256sum "$_dir/$_bin_f" | awk '{ print tolower($1) }')"
        printf '%s  %s\n' "$_h" "$_bin_f" >> "$_sums"
        _saved="${_saved}${_saved:+,}\"${_bin_f}\""
      fi
    done
    if [ -x "$UNIXNU_SGDISK" ] || command -v "$UNIXNU_SGDISK" >/dev/null 2>&1; then
      "$UNIXNU_SGDISK" --print "$_dev" > "$_dir/sgdisk_${_lun}.txt" 2>&1 || true
      "$UNIXNU_SGDISK" --backup="$_dir/sgdisk_${_lun}.gpt" "$_dev" >/dev/null 2>&1 || true
      for _sf in "sgdisk_${_lun}.txt" "sgdisk_${_lun}.gpt"; do
        if [ -s "$_dir/$_sf" ]; then
          _h="$(sha256sum "$_dir/$_sf" | awk '{ print tolower($1) }')"
          printf '%s  %s\n' "$_h" "$_sf" >> "$_sums"
        fi
      done
    fi
  done

  _manifest="{\"schema_version\":1,\"created_at\":\"${_stamp}\",\"backup_dir\":\"$(unixnu_json_str "$_dir")\",\"device\":\"$(unixnu_json_str "$(unixnu_get_device)")\",\"slot_suffix\":\"$(unixnu_json_str "$(unixnu_get_slot_prop)")\",\"files\":[${_saved}]}"
  printf '%s\n' "$_manifest" > "$_dir/backup-manifest.json"
  printf '%s\n' "$_manifest" > "$UNIXNU_LATEST_BACKUP"
  sync
  printf '{"ok":true,"backup":%s}\n' "$_manifest"
}

cmd_verify_image() {
  _img="${1:-}"
  _want_sha="${2:-}"
  [ -n "$_img" ] || json_fail "请提供 installer.img 文件路径"
  _cur_idx="$(unixnu_bootctl_current_slot)" || json_fail "无法读取当前活动槽位"
  _inactive_idx="$(unixnu_inactive_idx "$_cur_idx")"
  _inactive_sfx="$(unixnu_slot_suffix_from_idx "$_inactive_idx")"
  _target_dev="$(unixnu_part_path "boot${_inactive_sfx}")" || json_fail "未找到目标空闲槽位分区 boot${_inactive_sfx}"
  _part_bytes="$(unixnu_block_size_bytes "$_target_dev")" || json_fail "无法读取 boot${_inactive_sfx} 分区大小"
  _hdr_err="$(unixnu_verify_boot_header "$_img" "$_part_bytes")" || json_fail "$_hdr_err"
  _actual_sha="$(unixnu_check_expected_sha "$_img" "$_want_sha")" || json_fail "$_actual_sha"
  _sz="$(wc -c < "$_img" | awk '{ print $1 }')"
  printf '{"ok":true,"image":"%s","size_bytes":%s,"sha256":"%s","target_slot":"boot%s","target_bytes":%s}\n' \
    "$(unixnu_json_str "$_img")" "$_sz" "$_actual_sha" "$_inactive_sfx" "$_part_bytes"
}

cmd_flash_installer() {
  _img="${1:-}"
  _want_sha="${2:-}"
  [ -n "$_img" ] || json_fail "请提供 installer.img 文件路径"
  _gate_errs="$(unixnu_collect_gate_errors 1 1)"
  [ -z "$_gate_errs" ] || json_fail "安全门禁拦截（零写盘）: $_gate_errs"

  _cur_idx="$(unixnu_bootctl_current_slot)" || json_fail "无法读取当前活动槽位（零写盘）"
  _active_sfx="$(unixnu_slot_suffix_from_idx "$_cur_idx")"
  _inactive_idx="$(unixnu_inactive_idx "$_cur_idx")"
  _inactive_sfx="$(unixnu_slot_suffix_from_idx "$_inactive_idx")"
  [ "$_inactive_sfx" != "$_active_sfx" ] || json_fail "槽位计算异常，拒绝写入活动槽位"

  _target_dev="$(unixnu_part_path "boot${_inactive_sfx}")" || json_fail "未找到空闲槽位分区 boot${_inactive_sfx}"
  _active_dev="$(unixnu_part_path "boot${_active_sfx}" 2>/dev/null || echo "")"
  [ "$_target_dev" != "$_active_dev" ] || json_fail "硬拦截：目标设备与当前活动槽位相同（${_target_dev}）"

  _part_bytes="$(unixnu_block_size_bytes "$_target_dev")" || json_fail "无法读取 boot${_inactive_sfx} 分区容量"
  _hdr_err="$(unixnu_verify_boot_header "$_img" "$_part_bytes")" || json_fail "镜像头/体积拦截（零写盘）: $_hdr_err"
  _sha="$(unixnu_check_expected_sha "$_img" "$_want_sha")" || json_fail "镜像哈希拦截（零写盘）: $_sha"
  _img_bytes="$(wc -c < "$_img" | awk '{ print $1 }')"

  # Write strictly to boot_${SLOT_INACTIVE}, never SLOT_ACTIVE.
  dd if="$_img" of="$_target_dev" bs=1048576 conv=notrunc 2>/dev/null || json_fail "写入 boot${_inactive_sfx} 失败"
  sync
  if command -v "$UNIXNU_BLOCKDEV" >/dev/null 2>&1; then
    "$UNIXNU_BLOCKDEV" --flushbufs "$_target_dev" >/dev/null 2>&1 || true
  fi
  _readback_sha="$(head -c "$_img_bytes" "$_target_dev" | sha256sum | awk '{ print tolower($1) }')"
  if [ "$_readback_sha" != "$_sha" ]; then
    json_fail "读回校验失败！expected=${_sha}, readback=${_readback_sha}（未切换启动槽位）"
  fi

  # Switch active slot to inactive WITHOUT calling mark-boot-successful (keep ABL retry rollback!).
  _bc_out="$(unixnu_bootctl_set_active_no_mark "$_inactive_idx" 2>&1)"
  _bc_rc=$?
  if [ "$_bc_rc" -ne 0 ]; then
    json_fail "镜像已读回校验通过，但 bootctl set-active-boot-slot ${_inactive_idx} 失败 (rc=$_bc_rc): $_bc_out"
  fi

  _stamp="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  _state="{\"verified\":true,\"flashed_at\":\"${_stamp}\",\"active_slot_at_flash\":\"boot${_active_sfx}\",\"target_slot\":\"boot${_inactive_sfx}\",\"target_idx\":${_inactive_idx},\"image_bytes\":${_img_bytes},\"sha256\":\"${_sha}\",\"marked_successful\":false}"
  printf '%s\n' "$_state" > "$UNIXNU_FLASH_STATE"
  sync
  printf '{"ok":true,"flash":%s,"recovery_hint":"未提前调用 mark-boot-successful，保留高通/小米 A/B retry 自动回退窗口。如首启异常且未自动回退，请使用另一台支持 USB-C OTG Fastboot 的手机切回 boot%s。"}\n' \
    "$_state" "$_active_sfx"
}

cmd_schedule_shrink() {
  _target_gib="${1:-$UNIXNU_DEFAULT_UNIXNU_GIB}"
  case "$_target_gib" in *[!0-9]*|"") json_fail "目标容量必须为整数 GiB" ;; esac
  if [ "$_target_gib" -lt "$UNIXNU_MIN_UNIXNU_GIB" ] || [ "$_target_gib" -gt "$UNIXNU_MAX_UNIXNU_GIB" ]; then
    json_fail "目标容量 ${_target_gib} GiB 超出允许范围 ${UNIXNU_MIN_UNIXNU_GIB}–${UNIXNU_MAX_UNIXNU_GIB} GiB"
  fi
  _gate_errs="$(unixnu_collect_gate_errors 1 1)"
  [ -z "$_gate_errs" ] || json_fail "安全门禁拦截: $_gate_errs"
  [ -f "$UNIXNU_FLASH_STATE" ] || json_fail "请先在「刷写安装器」页完成空闲槽位 installer.img 刷入与读回校验"

  _meta_df="$(unixnu_mount_stat_bytes "$UNIXNU_META_MOUNT")"
  _meta_free="$(printf '%s\n' "$_meta_df" | awk '{ print ($3!=""?$3:0) }')"
  if awk -v f="$_meta_free" -v m="$UNIXNU_MIN_META_FREE_BYTES" 'BEGIN { exit !(f < m) }'; then
    json_fail "/metadata 剩余空间不足 1 MiB（当前 ${_meta_free} B），无法写入 shrink_receipt.json"
  fi

  _raw_ud="$(unixnu_part_path userdata)" || json_fail "找不到 userdata 分区"
  _ud_disk="$(unixnu_parent_disk "$_raw_ud")" || json_fail "找不到 userdata 所在磁盘"
  _gpt="$(unixnu_gpt_find_part "$_ud_disk" userdata)" || json_fail "无法从 GPT 读取 userdata 分区范围"
  set -- $_gpt
  _ud_first="$1"; _ud_last="$2"; _last_usable="$3"

  _bounds="$(unixnu_calc_bounds "$_ud_first" "$_ud_last" "$_last_usable" "$_target_gib")" || json_fail "分区边界计算失败"
  set -- $_bounds
  _new_last="$1"; _ux_first="$2"; _ux_last="$3"

  _data_df="$(unixnu_mount_stat_bytes "$UNIXNU_DATA_MOUNT")"
  _data_used="$(printf '%s\n' "$_data_df" | awk '{ print ($2!=""?$2:0) }')"
  _new_ud_bytes="$(awk -v f="$_ud_first" -v nl="$_new_last" 'BEGIN { printf "%.0f", (nl - f + 1) * 4096 }')"
  _free_after="$(awk -v t="$_new_ud_bytes" -v u="$_data_used" 'BEGIN { printf "%.0f", t - u }')"
  if awk -v fa="$_free_after" -v min="$UNIXNU_MIN_ANDROID_FREE_AFTER_GIB" 'BEGIN { exit !(fa < min * 1073741824) }'; then
    json_fail "缩容后原安卓剩余空间不足 ${UNIXNU_MIN_ANDROID_FREE_AFTER_GIB} GiB（预计 ${_free_after} B）"
  fi

  _target_blocks="$(awk -v t="$_new_ud_bytes" 'BEGIN { printf "%.0f", int(t / 4096) }')"
  _stamp="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  _pending="{\"schema_version\":1,\"created_at\":\"${_stamp}\",\"target_unixnu_gib\":${_target_gib},\"userdata_first_lba\":${_ud_first},\"old_last_lba\":${_ud_last},\"new_last_lba\":${_new_last},\"unixnu_first_lba\":${_ux_first},\"unixnu_last_lba\":${_ux_last},\"target_userdata_bytes\":${_new_ud_bytes},\"target_f2fs_blocks\":${_target_blocks},\"android_used_bytes\":${_data_used},\"android_free_after_bytes\":${_free_after}}"
  _tmp="${UNIXNU_PENDING_SHRINK}.tmp.$$"
  printf '%s\n' "$_pending" > "$_tmp"
  sync
  mv -f "$_tmp" "$UNIXNU_PENDING_SHRINK"
  sync
  printf '{"ok":true,"pending":%s}\n' "$_pending"
}

cmd_cancel_shrink() {
  rm -f "$UNIXNU_PENDING_SHRINK"
  sync
  printf '{"ok":true,"cancelled":true}\n'
}

cmd_switch_macos() {
  _do_reboot="${1:-}"
  _cur_idx="$(unixnu_bootctl_current_slot)" || json_fail "无法读取当前活动槽位"
  _inactive_idx="$(unixnu_inactive_idx "$_cur_idx")"
  _inactive_sfx="$(unixnu_slot_suffix_from_idx "$_inactive_idx")"
  _chain="$(unixnu_verify_boot_chain "$_inactive_sfx")"
  echo "$_chain" | grep -q '"ok":true' || json_fail "目标槽位 boot${_inactive_sfx} 引导链校验未通过，拒绝切槽: $_chain"
  _target_boot="$(unixnu_part_path "boot${_inactive_sfx}")" || json_fail "未找到 boot${_inactive_sfx}"
  _magic="$(unixnu_head_magic_hex "$_target_boot" 0 8)"
  [ "$_magic" = "414e44524f494421" ] || json_fail "目标槽位 boot${_inactive_sfx} 缺少有效 ANDROID! 启动头"
  _out="$(unixnu_bootctl_set_active_no_mark "$_inactive_idx" 2>&1)" || json_fail "bootctl 切槽失败: $_out"
  if [ "$_do_reboot" = "--reboot" ] && [ "${UNIXNU_NO_REBOOT:-0}" != "1" ]; then
    sync
    $UNIXNU_REBOOT_CMD
  fi
  printf '{"ok":true,"switched_to":"boot%s","target_idx":%s,"marked_successful":false}\n' "$_inactive_sfx" "$_inactive_idx"
}

cmd_export_logs() {
  mkdir -p "$UNIXNU_BACKUP_ROOT" || json_fail "无法创建日志输出目录: $UNIXNU_BACKUP_ROOT"
  _stamp="$(date -u '+%Y%m%dT%H%M%SZ')"
  _out="$UNIXNU_BACKUP_ROOT/unixnu-diag-${_stamp}.log"
  {
    echo "=== UniXNU liuqin companion diagnostics ($_stamp) ==="
    echo "--- preflight ---"
    cmd_preflight
    echo "--- state files ---"
    for _f in "$UNIXNU_LATEST_BACKUP" "$UNIXNU_FLASH_STATE" "$UNIXNU_PENDING_SHRINK" "$UNIXNU_ATTEMPTED_SHRINK" "$UNIXNU_LAST_SHRINK_RESULT" "$UNIXNU_META_DIR/shrink_receipt.json"; do
      [ -f "$_f" ] && { echo "[$_f]"; cat "$_f"; echo ""; }
    done
    for _l in "$UNIXNU_STATE_DIR/post-fs-data.log" "$UNIXNU_STATE_DIR/service.log"; do
      [ -f "$_l" ] && { echo "[$_l]"; tail -n 120 "$_l"; echo ""; }
    done
    if command -v getprop >/dev/null 2>&1; then
      echo "--- safe props ---"
      for _k in ro.product.device ro.product.model ro.build.display.id ro.boot.slot_suffix ro.boot.flash.locked; do
        echo "$_k=$(getprop "$_k" 2>/dev/null)"
      done
    fi
  } > "$_out" 2>&1
  sync
  printf '{"ok":true,"log_path":"%s"}\n' "$(unixnu_json_str "$_out")"
}

cmd="${1:-preflight}"
[ "$#" -gt 0 ] && shift
case "$cmd" in
  preflight) cmd_preflight ;;
  probe-f2fs) cmd_probe_f2fs ;;
  probe-bootlun) cmd_probe_bootlun ;;
  backup) cmd_backup ;;
  verify-image) cmd_verify_image "$@" ;;
  flash-installer) cmd_flash_installer "$@" ;;
  schedule-shrink) cmd_schedule_shrink "$@" ;;
  cancel-shrink) cmd_cancel_shrink ;;
  switch-macos) cmd_switch_macos "$@" ;;
  export-logs) cmd_export_logs ;;
  *) json_fail "未知命令: $cmd" ;;
esac
