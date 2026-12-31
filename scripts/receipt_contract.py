# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Single source of truth for Mode 2 `shrink_receipt.json` contract.

Shared between:
  - Stage 3 installer (`installer/tablet/lossless.py`)
  - Stage 4 KernelSU companion module (`android-ksu-module/bin/receipt_contract.py`,
    copied from this file by `scripts/build-ksu-module.py`, with POSIX-shell parity
    verified by `scripts/check-stage4-ksu.py`).

Pure Python standard library only so it runs standalone in minimal environments."""
import hashlib
import json
import zlib
from datetime import datetime, timezone
from pathlib import Path

RECEIPT_SCHEMA_VERSION = 1
RECEIPT_MODE = 'mode2_encrypted'
SECTOR_BYTES = 4096
F2FS_BLOCK_BYTES = 4096
ALIGN_BYTES = 1024 * 1024
HEAD_DIGEST_BYTES = 8192
F2FS_MAGIC = 0xF2F52010
F2FS_SUPER_OFFSET = 1024
GIB = 1024 * 1024 * 1024

DEFAULT_UNIXNU_GIB = 40
MIN_UNIXNU_GIB = 32
MAX_UNIXNU_GIB = 50
MIN_ANDROID_FREE_AFTER_GIB = 20

RECEIPT_DIR = Path('/metadata/unixnu_dual_sys')
RECEIPT_PATH = RECEIPT_DIR / 'shrink_receipt.json'
CONSUMED_RECEIPT_PATH = RECEIPT_DIR / 'shrink_receipt.consumed.json'

RECEIPT_REQUIRED_FIELDS = (
    'schema_version',
    'mode',
    'userdata_first_lba',
    'old_last_lba',
    'new_last_lba',
    'sector_bytes',
    'target_unixnu_gib',
    'unixnu_first_lba',
    'unixnu_last_lba',
    'f2fs_blocks_after',
    'f2fs_block_bytes',
    'android_free_after_bytes',
    'head_8k_sha256',
    'created_at',
    'consumed',
    'crc32',
)


def compact_head_sha256(path, length=HEAD_DIGEST_BYTES):
    """Compute SHA-256 hex digest of the compact 8 KiB head of raw userdata."""
    with open(path, 'rb') as fh:
        data = fh.read(length)
    if len(data) != length:
        raise ValueError(f'cannot read {length} bytes from {path} for head digest')
    return hashlib.sha256(data).hexdigest()


def canonical_receipt_payload(receipt):
    """Serialize receipt fields (excluding crc32) deterministically for CRC32."""
    body = {k: v for k, v in receipt.items() if k != 'crc32'}
    return json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8')


def receipt_crc32(receipt):
    """Compute unsigned IEEE 802.3 CRC32 (matches Python zlib.crc32 and RFC 1952 gzip trailer)."""
    return zlib.crc32(canonical_receipt_payload(receipt)) & 0xffffffff


def align_unixnu_bounds(userdata_first, userdata_last, last_usable, target_unixnu_gib):
    """Compute contiguous 1 MiB / 4 KiB-aligned bounds keeping `userdata_first` strictly unchanged."""
    if not (MIN_UNIXNU_GIB <= target_unixnu_gib <= MAX_UNIXNU_GIB):
        raise ValueError(f'macOS 分区目标容量 {target_unixnu_gib} GiB 超出范围 {MIN_UNIXNU_GIB}–{MAX_UNIXNU_GIB} GiB')
    align_lbas = ALIGN_BYTES // SECTOR_BYTES
    desired_unixnu_lbas = target_unixnu_gib * GIB // SECTOR_BYTES
    raw_start = last_usable + 1 - desired_unixnu_lbas
    unixnu_first = (raw_start // align_lbas) * align_lbas
    new_userdata_last = unixnu_first - 1
    if not (userdata_first < new_userdata_last < unixnu_first <= last_usable):
        raise ValueError('calculated partition bounds overflow')
    return new_userdata_last, unixnu_first, last_usable


def make_receipt(
    *,
    userdata_first_lba,
    old_last_lba,
    new_last_lba,
    target_unixnu_gib,
    unixnu_first_lba,
    unixnu_last_lba,
    f2fs_blocks_after,
    android_free_after_bytes,
    head_8k_sha256,
    sector_bytes=SECTOR_BYTES,
    f2fs_block_bytes=F2FS_BLOCK_BYTES,
    created_at=None,
    consumed=False,
):
    """Build a CRC32-protected Mode 2 shrink verification receipt."""
    rec = {
        'schema_version': RECEIPT_SCHEMA_VERSION,
        'mode': RECEIPT_MODE,
        'userdata_first_lba': int(userdata_first_lba),
        'old_last_lba': int(old_last_lba),
        'new_last_lba': int(new_last_lba),
        'sector_bytes': int(sector_bytes),
        'target_unixnu_gib': int(target_unixnu_gib),
        'unixnu_first_lba': int(unixnu_first_lba),
        'unixnu_last_lba': int(unixnu_last_lba),
        'f2fs_blocks_after': int(f2fs_blocks_after),
        'f2fs_block_bytes': int(f2fs_block_bytes),
        'android_free_after_bytes': int(android_free_after_bytes),
        'head_8k_sha256': str(head_8k_sha256).lower(),
        'created_at': created_at or datetime.now(timezone.utc).isoformat(),
        'consumed': bool(consumed),
    }
    rec['crc32'] = receipt_crc32(rec)
    return rec


def verify_receipt_dict(
    rec,
    *,
    live_userdata_first,
    live_userdata_last,
    last_usable,
    live_head_8k_sha256,
    expected_target_gib=None,
):
    """Validate receipt dictionary against live GPT geometry and compact 8 KiB raw head SHA-256."""
    if not isinstance(rec, dict):
        raise ValueError('缩容校验凭证格式无效')
    missing = [k for k in RECEIPT_REQUIRED_FIELDS if k not in rec]
    if missing:
        raise ValueError(f'缩容校验凭证缺少必需字段: {missing}')
    if rec['schema_version'] != RECEIPT_SCHEMA_VERSION:
        raise ValueError(f'不支持的凭证版本: {rec["schema_version"]}')
    if rec['mode'] != RECEIPT_MODE:
        raise ValueError(f'凭证模式不匹配: {rec["mode"]}')
    if rec['consumed'] is not False:
        raise ValueError('该缩容校验凭证已被消费，禁止重复执行 GPT 分割')
    actual_crc = receipt_crc32(rec)
    if int(rec['crc32']) != actual_crc:
        raise ValueError(f'缩容校验凭证 CRC32 校验失败（expected={actual_crc:#x}, got={rec["crc32"]}）')
    if rec['sector_bytes'] != SECTOR_BYTES:
        raise ValueError(f'扇区大小不匹配: {rec["sector_bytes"]} != {SECTOR_BYTES}')
    if rec['f2fs_block_bytes'] != F2FS_BLOCK_BYTES:
        raise ValueError(f'F2FS 块大小不匹配: {rec["f2fs_block_bytes"]}')
    if rec['userdata_first_lba'] != live_userdata_first:
        raise ValueError(
            f'userdata 起始 LBA 已变化（凭证={rec["userdata_first_lba"]}, 当前={live_userdata_first}），硬拦截禁止修改 GPT'
        )
    if rec['old_last_lba'] != live_userdata_last:
        raise ValueError(
            f'userdata 原末尾 LBA 已变化（凭证={rec["old_last_lba"]}, 当前={live_userdata_last}），硬拦截禁止修改 GPT'
        )

    first = rec['userdata_first_lba']
    new_last = rec['new_last_lba']
    old_last = rec['old_last_lba']
    u_first = rec['unixnu_first_lba']
    u_last = rec['unixnu_last_lba']
    if not (first < new_last < old_last):
        raise ValueError('凭证中的新 userdata 边界非法')
    if not (new_last + 1 == u_first and u_first <= u_last <= last_usable):
        raise ValueError('凭证中的 unixnu 分区边界越界或不连续')
    if (u_first * SECTOR_BYTES) % ALIGN_BYTES != 0:
        raise ValueError('凭证中的 unixnu 起始地址未按 1 MiB / 4 KiB 边界对齐')
    if not (MIN_UNIXNU_GIB <= rec['target_unixnu_gib'] <= MAX_UNIXNU_GIB):
        raise ValueError(
            f'凭证中的目标 unixnu 容量 {rec["target_unixnu_gib"]} GiB 超出允许范围 {MIN_UNIXNU_GIB}–{MAX_UNIXNU_GIB} GiB'
        )
    if expected_target_gib is not None and rec['target_unixnu_gib'] != int(expected_target_gib):
        raise ValueError(
            f'滑块选择 {expected_target_gib} GiB 与凭证记录 {rec["target_unixnu_gib"]} GiB 不一致'
        )

    new_userdata_bytes = (new_last - first + 1) * SECTOR_BYTES
    if rec['f2fs_blocks_after'] * rec['f2fs_block_bytes'] > new_userdata_bytes:
        raise ValueError('凭证记录的缩容后 F2FS 块数超出新 userdata 分区容量')
    if rec['android_free_after_bytes'] < MIN_ANDROID_FREE_AFTER_GIB * GIB:
        raise ValueError(f'缩容后原安卓剩余空间不足 {MIN_ANDROID_FREE_AFTER_GIB} GiB')

    if rec['head_8k_sha256'] != str(live_head_8k_sha256).lower():
        raise ValueError('裸 userdata 前 8 KiB 校验哈希与凭证不一致（磁盘头部可能已被改动），硬拦截禁止修改 GPT')
    return rec


def _main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_make = sub.add_parser('make')
    p_make.add_argument('--userdata-first', type=int, required=True)
    p_make.add_argument('--old-last', type=int, required=True)
    p_make.add_argument('--new-last', type=int, required=True)
    p_make.add_argument('--target-gib', type=int, required=True)
    p_make.add_argument('--unixnu-first', type=int, required=True)
    p_make.add_argument('--unixnu-last', type=int, required=True)
    p_make.add_argument('--f2fs-blocks-after', type=int, required=True)
    p_make.add_argument('--android-free-after', type=int, required=True)
    p_make.add_argument('--head-sha256', required=True)
    p_make.add_argument('--created-at', default=None)
    p_crc = sub.add_parser('crc32')
    p_crc.add_argument('path')
    p_bounds = sub.add_parser('bounds')
    p_bounds.add_argument('--userdata-first', type=int, required=True)
    p_bounds.add_argument('--userdata-last', type=int, required=True)
    p_bounds.add_argument('--last-usable', type=int, required=True)
    p_bounds.add_argument('--target-gib', type=int, required=True)
    p_val = sub.add_parser('validate')
    p_val.add_argument('receipt_path')
    p_val.add_argument('raw_device')
    p_val.add_argument('--userdata-first', type=int, required=True)
    p_val.add_argument('--userdata-last', type=int, required=True)
    p_val.add_argument('--last-usable', type=int, required=True)
    p_val.add_argument('--expected-target-gib', type=int, default=None)

    args = parser.parse_args()
    if args.cmd == 'make':
        rec = make_receipt(
            userdata_first_lba=args.userdata_first,
            old_last_lba=args.old_last,
            new_last_lba=args.new_last,
            target_unixnu_gib=args.target_gib,
            unixnu_first_lba=args.unixnu_first,
            unixnu_last_lba=args.unixnu_last,
            f2fs_blocks_after=args.f2fs_blocks_after,
            android_free_after_bytes=args.android_free_after,
            head_8k_sha256=args.head_sha256,
            created_at=args.created_at,
        )
        print(json.dumps(rec, sort_keys=True, separators=(',', ':')))
    elif args.cmd == 'crc32':
        rec = json.loads(Path(args.path).read_text(encoding='utf-8'))
        print(receipt_crc32(rec))
    elif args.cmd == 'bounds':
        new_last, u_first, u_last = align_unixnu_bounds(
            args.userdata_first, args.userdata_last, args.last_usable, args.target_gib
        )
        print(json.dumps({'new_userdata_last': new_last, 'unixnu_first': u_first, 'unixnu_last': u_last}))
    elif args.cmd == 'validate':
        rec = json.loads(Path(args.receipt_path).read_text(encoding='utf-8'))
        live_sha = compact_head_sha256(args.raw_device, HEAD_DIGEST_BYTES)
        verify_receipt_dict(
            rec,
            live_userdata_first=args.userdata_first,
            live_userdata_last=args.userdata_last,
            last_usable=args.last_usable,
            live_head_8k_sha256=live_sha,
            expected_target_gib=args.expected_target_gib,
        )
        print(json.dumps({'valid': True, 'target_unixnu_gib': rec['target_unixnu_gib']}))


if __name__ == '__main__':
    _main()
