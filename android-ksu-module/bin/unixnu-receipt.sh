#!/system/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Shared Mode 2 shrink_receipt.json builder/validator.
# Uses canonical receipt_contract.py (copied from scripts/receipt_contract.py at package time)
# when python3 is present, and falls back to bit-exact POSIX sh + gzip RFC-1952 CRC32 on stock MIUI 14.

UNIXNU_RC_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
UNIXNU_RC_PY=""
if [ -f "$UNIXNU_RC_DIR/receipt_contract.py" ]; then
  UNIXNU_RC_PY="$UNIXNU_RC_DIR/receipt_contract.py"
elif [ -f "$UNIXNU_RC_DIR/../../scripts/receipt_contract.py" ]; then
  UNIXNU_RC_PY="$UNIXNU_RC_DIR/../../scripts/receipt_contract.py"
fi

# Print IEEE 802.3 CRC32 (matches Python zlib.crc32) of stdin via RFC 1952 gzip trailer.
unixnu_ieee_crc32_stdin() {
  _gzip_cmd="gzip"; command -v ux_gzip >/dev/null 2>&1 && _gzip_cmd="ux_gzip"
  _od_cmd="od"; command -v ux_od >/dev/null 2>&1 && _od_cmd="ux_od"
  _awk_cmd="awk"; command -v ux_awk >/dev/null 2>&1 && _awk_cmd="ux_awk"
  "$_gzip_cmd" -1 -c 2>/dev/null | tail -c 8 | "$_od_cmd" -An -tu1 -N 4 -v | "$_awk_cmd" '
    { for (i=1; i<=NF; i++) b[n++] = $i + 0 }
    END {
      if (n != 4) exit 1
      crc = b[0] + b[1]*256 + b[2]*65536 + b[3]*16777216
      printf "%.0f\n", crc
    }
  '
}

# Pure POSIX 1 MiB / 4 KiB alignment calculator matching receipt_contract.align_unixnu_bounds().
# Args: <userdata_first> <userdata_last> <last_usable> <target_unixnu_gib>
# Prints: "<new_userdata_last> <unixnu_first> <unixnu_last>"
unixnu_calc_bounds() {
  _uf="$1"
  _ul="$2"
  _lu="$3"
  _tg="$4"
  if [ "${UNIXNU_FORCE_POSIX_RECEIPT:-0}" != "1" ] && [ -n "$UNIXNU_RC_PY" ] && command -v python3 >/dev/null 2>&1; then
    _out="$(python3 "$UNIXNU_RC_PY" bounds --userdata-first "$_uf" --userdata-last "$_ul" --last-usable "$_lu" --target-gib "$_tg")" || return 1
    printf '%s\n' "$_out" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["new_userdata_last"], d["unixnu_first"], d["unixnu_last"])'
    return $?
  fi
  awk -v uf="$_uf" -v lu="$_lu" -v tg="$_tg" '
    BEGIN {
      if (tg < 32 || tg > 50) exit 2
      sector = 4096
      align_lbas = 256        # 1 MiB / 4 KiB
      gib_lbas = 262144       # 1 GiB / 4 KiB
      desired = tg * gib_lbas
      raw_start = lu + 1 - desired
      unixnu_first = int(raw_start / align_lbas) * align_lbas
      new_last = unixnu_first - 1
      if (!(uf < new_last && new_last < unixnu_first && unixnu_first <= lu)) exit 3
      printf "%.0f %.0f %.0f\n", new_last, unixnu_first, lu
    }
  '
}

# Emit canonical Mode 2 shrink_receipt.json matching receipt_contract.make_receipt() byte-for-byte.
# Args: <ud_first> <old_last> <new_last> <target_gib> <unixnu_first> <unixnu_last>
#       <f2fs_blocks_after> <android_free_after_bytes> <head_8k_sha256> [created_at]
unixnu_make_receipt_json() {
  _uf="$1"
  _ol="$2"
  _nl="$3"
  _tg="$4"
  _xf="$5"
  _xl="$6"
  _fb="$7"
  _af="$8"
  _hs="$(printf '%s' "$9" | tr 'A-F' 'a-f')"
  _ts="${10:-$(date -u '+%Y-%m-%dT%H:%M:%S+00:00')}"

  if [ "${UNIXNU_FORCE_POSIX_RECEIPT:-0}" != "1" ] && [ -n "$UNIXNU_RC_PY" ] && command -v python3 >/dev/null 2>&1; then
    python3 "$UNIXNU_RC_PY" make \
      --userdata-first "$_uf" \
      --old-last "$_ol" \
      --new-last "$_nl" \
      --target-gib "$_tg" \
      --unixnu-first "$_xf" \
      --unixnu-last "$_xl" \
      --f2fs-blocks-after "$_fb" \
      --android-free-after "$_af" \
      --head-sha256 "$_hs" \
      --created-at "$_ts"
    return $?
  fi

  # Keys sorted strictly in ASCII order matching json.dumps(body, sort_keys=True, separators=(',', ':'))
  _body="{\"android_free_after_bytes\":${_af},\"consumed\":false,\"created_at\":\"${_ts}\",\"f2fs_block_bytes\":4096,\"f2fs_blocks_after\":${_fb},\"head_8k_sha256\":\"${_hs}\",\"mode\":\"mode2_encrypted\",\"new_last_lba\":${_nl},\"old_last_lba\":${_ol},\"schema_version\":1,\"sector_bytes\":4096,\"target_unixnu_gib\":${_tg},\"unixnu_first_lba\":${_xf},\"unixnu_last_lba\":${_xl},\"userdata_first_lba\":${_uf}}"
  _crc="$(printf '%s' "$_body" | unixnu_ieee_crc32_stdin)" || return 1
  printf '{"android_free_after_bytes":%s,"consumed":false,"crc32":%s,"created_at":"%s","f2fs_block_bytes":4096,"f2fs_blocks_after":%s,"head_8k_sha256":"%s","mode":"mode2_encrypted","new_last_lba":%s,"old_last_lba":%s,"schema_version":1,"sector_bytes":4096,"target_unixnu_gib":%s,"unixnu_first_lba":%s,"unixnu_last_lba":%s,"userdata_first_lba":%s}\n' \
    "$_af" "$_crc" "$_ts" "$_fb" "$_hs" "$_nl" "$_ol" "$_tg" "$_xf" "$_xl" "$_uf"
}

unixnu_write_receipt_atomic() {
  # Args: <dest_path> <json_content>
  _dst="$1"
  _json="$2"
  _dir="$(dirname -- "$_dst")"
  mkdir -p "$_dir" || return 1
  _tmp="${_dst}.tmp.$$"
  printf '%s\n' "$_json" > "$_tmp" || { rm -f "$_tmp"; return 1; }
  sync
  mv -f "$_tmp" "$_dst" || { rm -f "$_tmp"; return 1; }
  if command -v chcon >/dev/null 2>&1; then
    chcon u:object_r:metadata_file:s0 "$_dst" 2>/dev/null || true
    chcon u:object_r:metadata_file:s0 "$_dir" 2>/dev/null || true
  fi
  sync
  return 0
}

if [ "${1:-}" = "make" ]; then
  shift
  unixnu_make_receipt_json "$@"
elif [ "${1:-}" = "bounds" ]; then
  shift
  unixnu_calc_bounds "$@"
fi
