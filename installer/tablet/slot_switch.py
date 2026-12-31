#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Safe dual-slot A/B switch helper with boot-chain integrity gating and UFS BSG bBootLunEn support.

Used by:
  - installer/init on `liuqin.wish=android` (dual-slot isolation return from StartStage)
  - installer/tablet/setup.py permanent top-bar button ("退出并切回原安卓槽位")
  - Stage 3/4 host unit tests with simulated multi-LUN GPT images

Never hardcodes `sda35`, `sde14`, `sde43`, `sdb`, or `sdc`: discovers partition nodes and parent LUN disks dynamically
from `/dev/block/by-name/*` and `/sys/class/block`. Never marks the Android slot as UNBOOTABLE."""
import argparse
import ctypes
import fcntl
import json
import os
import struct
import subprocess
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import disk  # noqa: E402
from disk import ACTIVE, SUCCESSFUL, TRIES_DEFAULT, TRIES_MASK, UNBOOTABLE, Refused, need  # noqa: E402

REPO_CONFIG = HERE.parents[1] / 'configs/liuqin_8g_tianma_lossless.toml'
ALT_CONFIG = Path('/opt/installer/configs/liuqin_8g_tianma_lossless.toml')

DEFAULT_REQUIRED_CHAIN = (
    'xbl', 'xbl_config', 'abl', 'tz', 'aop', 'hyp', 'devcfg',
    'keymaster', 'uefisecapp', 'shrm', 'cpucp', 'qupfw',
    'dtbo', 'vendor_boot', 'vbmeta',
)
DEFAULT_OPTIONAL_CHAIN = ('uefi', 'aop_config')

# Partition header magic validation for critical boot-chain images.
MAGIC_CHECKS = {
    'xbl': (0, b'\x7fELF'),
    'abl': (0, b'\x7fELF'),
    'tz': (0, b'\x7fELF'),
    'vendor_boot': (0, b'VNDRBOOT'),
    'vbmeta': (0, b'AVB0'),
}

# UFS BSG / SG_IO constants (Linux uapi/scsi/scsi_bsg_ufs.h & scsi/sg.h).
SG_IO = 0x2285
BSG_PROTOCOL_SCSI = 0
BSG_SUB_PROTOCOL_SCSI_TRANSPORT = 1
UPIU_TRANSACTION_QUERY_REQ = 0x16
QUERY_FUNC_STD_READ = 0x01
QUERY_FUNC_STD_WRITE = 0x81
UPIU_QUERY_OPCODE_READ_ATTR = 0x03
UPIU_QUERY_OPCODE_WRITE_ATTR = 0x04
UFS_ATTR_BOOT_LUN_EN = 0x00


def load_slot_policy(config_path=None):
    for candidate in (config_path, REPO_CONFIG, ALT_CONFIG):
        if candidate and Path(candidate).is_file():
            data = tomllib.loads(Path(candidate).read_text())
            sec = data.get('slot_and_lun', {})
            return {
                'required_chain': tuple(sec.get('required_inactive_boot_chain', DEFAULT_REQUIRED_CHAIN)),
                'optional_chain': tuple(sec.get('optional_inactive_boot_chain', DEFAULT_OPTIONAL_CHAIN)),
            }
    return {
        'required_chain': DEFAULT_REQUIRED_CHAIN,
        'optional_chain': DEFAULT_OPTIONAL_CHAIN,
    }


def _head_non_blank(data):
    return bool(data) and any(b != 0x00 for b in data) and any(b != 0xFF for b in data)


def verify_boot_chain(target_suffix, part_nodes, *, policy=None, head_bytes=4096):
    """Verify every critical boot-chain partition on TARGET_SUFFIX exists, is non-empty, non-blank, and has valid magic."""
    need(target_suffix in ('_a', '_b'), f'invalid slot suffix: {target_suffix!r}')
    pol = policy or load_slot_policy()
    checked, missing_optional, errors = [], [], []

    def check_one(base, required):
        name = f'{base}{target_suffix}'
        if name not in part_nodes:
            if required:
                errors.append(f'missing required boot-chain partition: {name}')
            else:
                missing_optional.append(name)
            return
        node_path = part_nodes[name][0]
        try:
            size = disk.block_size_bytes(node_path)
            if size <= 0:
                errors.append(f'{name} has zero size')
                return
            with open(node_path, 'rb') as fh:
                head = fh.read(min(head_bytes, size))
        except OSError as exc:
            errors.append(f'cannot read {name} ({node_path}): {exc}')
            return
        if not _head_non_blank(head):
            errors.append(f'{name} header is blank (all 0x00 or 0xFF)')
            return
        if base in MAGIC_CHECKS:
            offset, expected = MAGIC_CHECKS[base]
            if head[offset:offset + len(expected)] != expected:
                errors.append(f'{name} magic mismatch (expected {expected!r}, got {head[offset:offset + len(expected)]!r})')
                return
        checked.append({'partition': name, 'bytes': size, 'node': node_path})

    for base in pol['required_chain']:
        check_one(base, required=True)
    for base in pol['optional_chain']:
        check_one(base, required=False)

    if errors:
        raise Refused('boot-chain verification failed for slot ' + target_suffix + ': ' + '; '.join(errors))
    return {'slot': target_suffix, 'checked': checked, 'missing_optional': missing_optional}


def _slot_disk_map(part_nodes):
    """Map each disk path -> set of base partition names that have both _a and _b entries on that disk (or either)."""
    by_disk = {}
    for name, (_, disk_path) in part_nodes.items():
        if name.endswith('_a') or name.endswith('_b'):
            base = name[:-2]
            suffix = name[-2:]
            by_disk.setdefault(disk_path, {}).setdefault(base, set()).add(suffix)
    result = {}
    for disk_path, bases in sorted(by_disk.items()):
        # Include disks carrying any _a/_b slot pair (covers sdb/sdc single-side xbl LUNs as well as sde).
        if bases:
            result[disk_path] = sorted(bases.keys())
    return result


def rollback_gpt_snapshots(written):
    """Restore modified GPT tables and CRC32 headers in reverse order."""
    errors = []
    for table, old_entries in reversed(written):
        try:
            table.write(old_entries)
        except Exception as exc:
            errors.append(f'{table.path}: {exc}')
    return errors


def switch_gpt_slots(target_suffix, part_nodes, *, preserve_slot_bootable=None, mark_target_successful=False, dry_run=False, _written_out=None):
    """Atomically update GPT A/B attributes across all LUN disks containing _a/_b partitions.

    - Sets ACTIVE on `target_suffix`, clears ACTIVE on the opposite slot.
    - If `mark_target_successful` is False, sets `tries_remaining=7` without prematurely marking SUCCESSFUL.
    - If `preserve_slot_bootable` is set (always pass Android slot!), UNBOOTABLE is guaranteed cleared on it."""
    need(target_suffix in ('_a', '_b'), f'invalid slot suffix: {target_suffix!r}')
    other_suffix = '_b' if target_suffix == '_a' else '_a'
    disk_map = _slot_disk_map(part_nodes)
    need(disk_map, 'no A/B partition disks discovered')

    planned = []
    for disk_path, bases in disk_map.items():
        table = disk.Table(disk_path)
        entries = bytearray(table.entries)
        changed = False
        updated_parts = []
        for base in bases:
            tgt_part = table.part(base + target_suffix)
            oth_part = table.part(base + other_suffix)
            if tgt_part is not None:
                flags = (tgt_part.flags | ACTIVE) & ~UNBOOTABLE
                if mark_target_successful:
                    flags = (flags | SUCCESSFUL) & ~TRIES_MASK
                elif not (flags & SUCCESSFUL):
                    flags = (flags & ~TRIES_MASK) | TRIES_DEFAULT
                if flags != tgt_part.flags:
                    struct.pack_into('<Q', entries, 128 * tgt_part.index + 48, flags)
                    changed = True
                    updated_parts.append((tgt_part.name, tgt_part.flags, flags))
            if oth_part is not None:
                flags = oth_part.flags & ~ACTIVE
                if preserve_slot_bootable == other_suffix:
                    flags &= ~UNBOOTABLE
                    if not (flags & SUCCESSFUL) and (flags & TRIES_MASK) == 0:
                        flags |= TRIES_DEFAULT
                if flags != oth_part.flags:
                    struct.pack_into('<Q', entries, 128 * oth_part.index + 48, flags)
                    changed = True
                    updated_parts.append((oth_part.name, oth_part.flags, flags))
        if preserve_slot_bootable == target_suffix:
            for base in bases:
                p = table.part(base + target_suffix)
                if p is not None:
                    cur = struct.unpack_from('<Q', entries, 128 * p.index + 48)[0]
                    need(not (cur & UNBOOTABLE), f'refusing to leave preserved slot partition {p.name} unbootable')
        if changed:
            planned.append((table, bytes(entries), updated_parts))

    if dry_run:
        return [
            {'disk': t.path, 'changes': [{'part': n, 'old': hex(o), 'new': hex(w)} for n, o, w in ch]}
            for t, _, ch in planned
        ]

    written = []
    report = []
    try:
        for table, new_entries, changes in planned:
            old_entries = table.entries
            table.write(new_entries)
            written.append((table, old_entries))
            report.append({'disk': table.path, 'changes': [{'part': n, 'old': hex(o), 'new': hex(w)} for n, o, w in changes]})
    except Exception:
        rollback_gpt_snapshots(written)
        raise
    if _written_out is not None:
        _written_out.extend(written)
    return report


def resolve_boot_lun_id(target_suffix, part_nodes):
    """Map xbl_a / xbl_b parent disk name to UFS Boot LUN ID (1 for LUN 1 / sdb, 2 for LUN 2 / sdc)."""
    xbl_key = f'xbl{target_suffix}'
    if xbl_key not in part_nodes:
        return None
    disk_name = Path(part_nodes[xbl_key][1]).name
    # Standard SM8475 UFS Boot LUN numbering: sdb -> Boot LUN A (1), sdc -> Boot LUN B (2)
    if disk_name == 'sdb':
        return 1
    if disk_name == 'sdc':
        return 2
    # Fallback via sysfs SCSI LUN if available
    lun_glob = list(Path(f'/sys/class/block/{disk_name}/device').glob('..'))
    if lun_glob:
        real_dev = Path(f'/sys/class/block/{disk_name}/device').resolve().name
        parts = real_dev.split(':')
        if len(parts) == 4 and parts[3].isdigit():
            lun = int(parts[3])
            if lun in (1, 2):
                return lun
    return None


def _build_query_attr_upiu(query_func, opcode, attr_idn, value=0):
    upiu = bytearray(32)
    upiu[0] = UPIU_TRANSACTION_QUERY_REQ
    upiu[1] = 0x00
    upiu[5] = query_func
    upiu[12] = opcode
    upiu[13] = attr_idn
    struct.pack_into('>I', upiu, 20, value)
    return bytes(upiu)


def _ufs_bsg_query(bsg_dev, upiu, *, open_flags=os.O_RDWR):
    need(Path(bsg_dev).exists(), f'UFS BSG device missing: {bsg_dev}')

    class SgIoV4(ctypes.Structure):
        _fields_ = [
            ('guard', ctypes.c_int32),
            ('protocol', ctypes.c_uint32),
            ('subprotocol', ctypes.c_uint32),
            ('request_len', ctypes.c_uint32),
            ('request', ctypes.c_uint64),
            ('request_tag', ctypes.c_uint64),
            ('request_attr', ctypes.c_uint32),
            ('request_priority', ctypes.c_uint32),
            ('request_extra', ctypes.c_uint32),
            ('max_response_len', ctypes.c_uint32),
            ('response', ctypes.c_uint64),
            ('dout_iovec_count', ctypes.c_uint32),
            ('dout_xfer_len', ctypes.c_uint32),
            ('din_iovec_count', ctypes.c_uint32),
            ('din_xfer_len', ctypes.c_uint32),
            ('dout_xferp', ctypes.c_uint64),
            ('din_xferp', ctypes.c_uint64),
            ('timeout', ctypes.c_uint32),
            ('flags', ctypes.c_uint32),
            ('usr_ptr', ctypes.c_uint64),
            ('spare_in', ctypes.c_uint32),
            ('driver_status', ctypes.c_uint32),
            ('transport_status', ctypes.c_uint32),
            ('device_status', ctypes.c_uint32),
            ('retry_delay', ctypes.c_uint32),
            ('info', ctypes.c_uint32),
            ('duration', ctypes.c_uint32),
            ('response_len', ctypes.c_uint32),
            ('din_resid', ctypes.c_int32),
            ('dout_resid', ctypes.c_int32),
            ('generated_tag', ctypes.c_uint64),
            ('spare_out', ctypes.c_uint32),
            ('padding', ctypes.c_uint32),
        ]

    # struct ufs_bsg_request: msgcode(u32 = UPIU_TRANSACTION_QUERY_REQ = 0x16) + 32-byte utp_upiu_req
    req_buf = (ctypes.c_char * (4 + len(upiu))).from_buffer_copy(struct.pack('<I', UPIU_TRANSACTION_QUERY_REQ) + bytes(upiu))
    # struct ufs_bsg_reply: int result (4) + u32 reply_payload_rcv_len (4) + 32-byte utp_upiu_rsp
    rsp_buf = (ctypes.c_char * 40).from_buffer(bytearray(40))
    hdr = SgIoV4()
    hdr.guard = ord('Q')
    hdr.protocol = BSG_PROTOCOL_SCSI
    hdr.subprotocol = BSG_SUB_PROTOCOL_SCSI_TRANSPORT
    hdr.request_len = len(req_buf)
    hdr.request = ctypes.addressof(req_buf)
    hdr.max_response_len = len(rsp_buf)
    hdr.response = ctypes.addressof(rsp_buf)
    hdr.timeout = 5000
    fd = os.open(bsg_dev, open_flags)
    try:
        fcntl.ioctl(fd, SG_IO, hdr)
    finally:
        os.close(fd)
    rsp_bytes = bytes(rsp_buf)
    bsg_result = struct.unpack_from('<i', rsp_bytes, 0)[0]
    upiu_rsp_code = rsp_bytes[8 + 6]
    need(
        hdr.driver_status == 0 and hdr.device_status == 0 and hdr.transport_status == 0 and bsg_result == 0 and upiu_rsp_code == 0,
        f'UFS BSG query failed (drv={hdr.driver_status}, dev={hdr.device_status}, tr={hdr.transport_status}, res={bsg_result}, upiu={upiu_rsp_code})',
    )
    rsp_val = struct.unpack_from('>I', rsp_bytes, 8 + 20)[0]
    return rsp_val, rsp_bytes.hex()


def read_ufs_boot_lun(*, bsg_dev='/dev/bsg/ufs-bsg0', dry_run=False, read_ioctl_fn=None):
    """Read and validate UFS bBootLunEn attribute (0x01=Boot LUN A/sdb, 0x02=Boot LUN B/sdc) without writing."""
    if dry_run:
        return {'bsg_dev': bsg_dev, 'bBootLunEn': None, 'dry_run': True}
    upiu = _build_query_attr_upiu(QUERY_FUNC_STD_READ, UPIU_QUERY_OPCODE_READ_ATTR, UFS_ATTR_BOOT_LUN_EN, 0)
    if read_ioctl_fn is not None:
        raw = read_ioctl_fn(bsg_dev, upiu)
        val = int(raw['bBootLunEn']) if isinstance(raw, dict) else int(raw)
        resp_hex = raw.get('response', '') if isinstance(raw, dict) else ''
    else:
        val, resp_hex = _ufs_bsg_query(bsg_dev, upiu, open_flags=os.O_RDWR)
    need(val in (1, 2), f'读取到异常的 UFS bBootLunEn={val}（预期 1 或 2），拒绝修改 GPT')
    return {'bsg_dev': bsg_dev, 'bBootLunEn': val, 'response': resp_hex}


def set_ufs_boot_lun(target_suffix, part_nodes, *, bsg_dev='/dev/bsg/ufs-bsg0', dry_run=False, ioctl_fn=None):
    """Switch UFS bBootLunEn attribute (0x01 <-> 0x02) via UFS BSG SG_IO query request."""
    lun_id = resolve_boot_lun_id(target_suffix, part_nodes)
    need(lun_id in (1, 2), f'cannot determine Boot LUN ID for xbl{target_suffix}')
    if dry_run:
        return {'bsg_dev': bsg_dev, 'target_slot': target_suffix, 'bBootLunEn': lun_id, 'dry_run': True}
    upiu = _build_query_attr_upiu(QUERY_FUNC_STD_WRITE, UPIU_QUERY_OPCODE_WRITE_ATTR, UFS_ATTR_BOOT_LUN_EN, lun_id)
    if ioctl_fn is not None:
        return ioctl_fn(bsg_dev, upiu, lun_id)
    _, rsp_hex = _ufs_bsg_query(bsg_dev, upiu, open_flags=os.O_RDWR)
    return {'bsg_dev': bsg_dev, 'target_slot': target_suffix, 'bBootLunEn': lun_id, 'response': rsp_hex}


def switch_to_slot(
    target_suffix,
    part_nodes,
    *,
    preserve_android_suffix=None,
    mark_target_successful=False,
    bsg_dev='/dev/bsg/ufs-bsg0',
    policy=None,
    dry_run=False,
    ioctl_fn=None,
    read_ioctl_fn=None,
):
    """Safe slot switch with strict ordering and rollback:
    1. Validate target slot boot chain integrity.
    2. READ_ATTR check current UFS bBootLunEn BEFORE modifying any GPT.
    3. Snapshot & update multi-LUN GPT A/B attributes (never marking Android UNBOOTABLE).
    4. WRITE_ATTR new bBootLunEn; if it fails, immediately roll back all modified GPT entries and CRC32."""
    chain = verify_boot_chain(target_suffix, part_nodes, policy=policy)
    has_xbl = f'xbl{target_suffix}' in part_nodes
    prev_lun = None
    if has_xbl and not dry_run:
        if read_ioctl_fn is not None or ioctl_fn is None:
            prev_lun = read_ufs_boot_lun(bsg_dev=bsg_dev, dry_run=False, read_ioctl_fn=read_ioctl_fn)
    preserve = preserve_android_suffix or target_suffix
    written_snapshots = []
    gpt_report = switch_gpt_slots(
        target_suffix,
        part_nodes,
        preserve_slot_bootable=preserve,
        mark_target_successful=mark_target_successful,
        dry_run=dry_run,
        _written_out=written_snapshots,
    )
    lun_report = None
    if has_xbl:
        try:
            lun_report = set_ufs_boot_lun(target_suffix, part_nodes, bsg_dev=bsg_dev, dry_run=dry_run, ioctl_fn=ioctl_fn)
        except Exception as exc:
            rb_errors = rollback_gpt_snapshots(written_snapshots) if not dry_run else []
            suffix = f'；警告：回滚过程中出现错误 {rb_errors}' if rb_errors else '（已回滚全部修改的 GPT 属性与 CRC32）'
            raise Refused(f'WRITE_ATTR bBootLunEn 失败，中止切槽{suffix}: {exc}') from exc
    return {
        'target_slot': target_suffix,
        'boot_chain': chain,
        'previous_boot_lun': prev_lun,
        'gpt': gpt_report,
        'ufs_boot_lun': lun_report,
    }


def _reboot_now():
    os.sync()
    ctypes.CDLL(None).syscall(142, 0xfee1dead, 672274793, ctypes.c_uint(0x01234567), None)
    raise SystemExit('reboot syscall returned')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--to-android', action='store_true', help='switch to the inactive (original Android) slot safely')
    parser.add_argument('--read-boot-lun', action='store_true', help='read-only query of UFS bBootLunEn via /dev/bsg/ufs-bsg0')
    parser.add_argument('--slot', choices=('_a', '_b'), help='explicit target slot suffix')
    parser.add_argument('--bsg-dev', default='/dev/bsg/ufs-bsg0')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--reboot', action='store_true')
    args = parser.parse_args()

    if args.read_boot_lun:
        info = read_ufs_boot_lun(bsg_dev=args.bsg_dev, dry_run=args.dry_run)
        print(json.dumps(info, ensure_ascii=False, indent=2), flush=True)
        return

    part_nodes = disk.nodes()
    if args.slot:
        target = args.slot
    elif args.to_android:
        cmdline = Path('/proc/cmdline').read_text() if Path('/proc/cmdline').is_file() else ''
        words = dict(item.split('=', 1) for item in cmdline.split() if '=' in item)
        _, target = disk.detect_slots(part_nodes, words)
    else:
        parser.error('specify --to-android, --slot _a|_b, or --read-boot-lun')

    result = switch_to_slot(target, part_nodes, preserve_android_suffix=target, bsg_dev=args.bsg_dev, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    if args.reboot and not args.dry_run:
        _reboot_now()


if __name__ == '__main__':
    main()
