# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Dual-mode lossless shrink state machine for Xiaomi Pad 6 Pro (`liuqin`, 8 GB / 128 GB).

Strictly enforces two-phase execution:
    inspect -> plan -> user hold-confirm (2000 ms) -> apply -> verify

Two modes are supported without touching or formatting Android user data:
  - Mode 1 (`mode1_plain_f2fs`): raw `userdata` offset 1024 has plaintext F2FS magic `0xF2F52010` (LE).
    Uses `f2fs.ko` (when kernel lacks built-in F2FS), static `f2fs-shrink` (`F2FS_IOC_RESIZE_FS`),
    `fsck.f2fs`, verifies `userdata.first` is immutable, commits backup GPT then primary GPT, and verifies.
  - Mode 2 (`mode2_encrypted`): factory MIUI 14 `metadata_encryption=aes-256-xts:wrappedkey_v0` ciphertext.
    Requires a valid unconsumed `/metadata/unixnu_dual_sys/shrink_receipt.json` generated earlier inside
    Android's `post-fs-data` phase (after online `dm-*` F2FS shrink). Validates CRC32, compact 8 KiB head
    SHA-256, immutable `first_lba`, 4 KiB / 1 MiB alignment, and Android >= 20 GiB free space; consumes/removes
    the receipt immediately after GPT commit & verify to prevent replay."""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path

import disk
import system
from disk import GIB, MIB, SECTOR, Refused, need

F2FS_MAGIC = 0xF2F52010
F2FS_SUPER_OFFSET = 1024
HEAD_DIGEST_BYTES = 8192
ALIGN_BYTES = MIB
DEFAULT_UNIXNU_GIB = 40
MIN_UNIXNU_GIB = 32
MAX_UNIXNU_GIB = 50
MIN_ANDROID_FREE_AFTER_GIB = 20
MIN_BATTERY_PERCENT = 50
HOLD_CONFIRM_MS = 2000

RECEIPT_DIR = Path('/metadata/unixnu_dual_sys')
RECEIPT_PATH = RECEIPT_DIR / 'shrink_receipt.json'
CONSUMED_RECEIPT_PATH = RECEIPT_DIR / 'shrink_receipt.consumed.json'
DEFAULT_F2FS_KO = Path('/opt/installer/installer/f2fs.ko')
DEFAULT_F2FS_SHRINK = '/usr/bin/f2fs-shrink'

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
    """Compute SHA-256 of the compact 8 KiB head of raw userdata."""
    with open(path, 'rb') as fh:
        data = fh.read(length)
    need(len(data) == length, f'cannot read {length} bytes from {path} for head digest')
    return hashlib.sha256(data).hexdigest()


def detect_userdata_mode(raw_device):
    """Detect whether raw userdata holds a plaintext F2FS superblock (Mode 1) or wrappedkey ciphertext (Mode 2)."""
    with open(raw_device, 'rb') as fh:
        fh.seek(F2FS_SUPER_OFFSET)
        raw_magic = fh.read(4)
    need(len(raw_magic) == 4, f'cannot read superblock offset {F2FS_SUPER_OFFSET} on {raw_device}')
    magic = struct.unpack('<I', raw_magic)[0]
    return 'mode1_plain_f2fs' if magic == F2FS_MAGIC else 'mode2_encrypted'


def _canonical_receipt_payload(receipt):
    body = {k: v for k, v in receipt.items() if k != 'crc32'}
    return json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8')


def receipt_crc32(receipt):
    return zlib.crc32(_canonical_receipt_payload(receipt)) & 0xffffffff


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
    sector_bytes=SECTOR,
    f2fs_block_bytes=4096,
    created_at=None,
    consumed=False,
):
    """Build a CRC-protected Mode 2 shrink verification receipt (contract shared with Stage 4 Android module)."""
    rec = {
        'schema_version': 1,
        'mode': 'mode2_encrypted',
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


def validate_receipt(receipt_path, raw_device, userdata_part, last_usable, *, expected_target_gib=None):
    """Strictly validate Mode 2 shrink receipt against live GPT and compact 8 KiB raw userdata head hash."""
    p = Path(receipt_path)
    need(p.is_file(), f'缺少模式 2 缩容校验凭证：{p}（请先在原安卓 KernelSU 伴侣模块完成在线预缩容）')
    try:
        rec = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Refused(f'缩容校验凭证无法解析: {exc}') from exc
    need(isinstance(rec, dict), '缩容校验凭证格式无效')
    missing = [k for k in RECEIPT_REQUIRED_FIELDS if k not in rec]
    need(not missing, f'缩容校验凭证缺少必需字段: {missing}')
    need(rec['schema_version'] == 1, f'不支持的凭证版本: {rec["schema_version"]}')
    need(rec['mode'] == 'mode2_encrypted', f'凭证模式不匹配: {rec["mode"]}')
    need(rec['consumed'] is False, '该缩容校验凭证已被消费，禁止重复执行 GPT 分割')
    actual_crc = receipt_crc32(rec)
    need(int(rec['crc32']) == actual_crc, f'缩容校验凭证 CRC32 校验失败（expected={actual_crc:#x}, got={rec["crc32"]}）')
    need(rec['sector_bytes'] == SECTOR, f'扇区大小不匹配: {rec["sector_bytes"]} != {SECTOR}')
    need(rec['f2fs_block_bytes'] == 4096, f'F2FS 块大小不匹配: {rec["f2fs_block_bytes"]}')
    need(rec['userdata_first_lba'] == userdata_part.first,
         f'userdata 起始 LBA 已变化（凭证={rec["userdata_first_lba"]}, 当前={userdata_part.first}），硬拦截禁止修改 GPT')
    need(rec['old_last_lba'] == userdata_part.last,
         f'userdata 原末尾 LBA 已变化（凭证={rec["old_last_lba"]}, 当前={userdata_part.last}），硬拦截禁止修改 GPT')

    first = rec['userdata_first_lba']
    new_last = rec['new_last_lba']
    old_last = rec['old_last_lba']
    u_first = rec['unixnu_first_lba']
    u_last = rec['unixnu_last_lba']
    need(first < new_last < old_last, '凭证中的新 userdata 边界非法')
    need(new_last + 1 == u_first and u_first <= u_last <= last_usable, '凭证中的 unixnu 分区边界越界或不连续')
    need((u_first * SECTOR) % ALIGN_BYTES == 0, '凭证中的 unixnu 起始地址未按 1 MiB / 4 KiB 边界对齐')
    need(MIN_UNIXNU_GIB <= rec['target_unixnu_gib'] <= MAX_UNIXNU_GIB,
         f'凭证中的目标 unixnu 容量 {rec["target_unixnu_gib"]} GiB 超出允许范围 {MIN_UNIXNU_GIB}–{MAX_UNIXNU_GIB} GiB')
    if expected_target_gib is not None:
        need(rec['target_unixnu_gib'] == int(expected_target_gib),
             f'滑块选择 {expected_target_gib} GiB 与凭证记录 {rec["target_unixnu_gib"]} GiB 不一致')

    new_userdata_bytes = (new_last - first + 1) * SECTOR
    need(rec['f2fs_blocks_after'] * rec['f2fs_block_bytes'] <= new_userdata_bytes,
         '凭证记录的缩容后 F2FS 块数超出新 userdata 分区容量')
    need(rec['android_free_after_bytes'] >= MIN_ANDROID_FREE_AFTER_GIB * GIB,
         f'缩容后原安卓剩余空间不足 {MIN_ANDROID_FREE_AFTER_GIB} GiB')

    live_head_sha = compact_head_sha256(raw_device, HEAD_DIGEST_BYTES)
    need(rec['head_8k_sha256'] == live_head_sha,
         '裸 userdata 前 8 KiB 校验哈希与凭证不一致（磁盘头部可能已被改动），硬拦截禁止修改 GPT')
    return rec


def consume_receipt(receipt_path, consumed_path=None):
    """Atomically mark a Mode 2 receipt consumed and remove the active receipt file so it cannot be replayed."""
    src = Path(receipt_path)
    dst = Path(consumed_path) if consumed_path else src.with_name(CONSUMED_RECEIPT_PATH.name)
    data = json.loads(src.read_text(encoding='utf-8'))
    data['consumed'] = True
    data['consumed_at'] = datetime.now(timezone.utc).isoformat()
    data['crc32'] = receipt_crc32(data)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, dst)
    src.unlink()
    dir_fd = os.open(str(src.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return dst


def check_battery_gate(battery, *, min_percent=MIN_BATTERY_PERCENT):
    """Enforce >= 50% battery unless charging."""
    if battery is None:
        raise Refused('无法读取电池状态，拒绝执行无损缩容或写盘（请确认电量 >= 50% 或接上充电器）')
    level, charging = battery
    if level < min_percent and not charging:
        raise Refused(f'当前电量 {level}%（低于 {min_percent}% 且未充电），硬拦截禁止缩容与写盘')


def read_f2fs_super_blocks(raw_device):
    """Read F2FS block_count (4 KiB blocks) from both plaintext superblocks in Mode 1."""
    with open(raw_device, 'rb') as fh:
        copies = fh.read(8192)
    need(len(copies) == 8192, 'cannot read both F2FS superblocks')
    s0 = copies[F2FS_SUPER_OFFSET:F2FS_SUPER_OFFSET + 3072]
    s1 = copies[4096 + F2FS_SUPER_OFFSET:4096 + F2FS_SUPER_OFFSET + 3072]
    need(s0 == s1 and struct.unpack_from('<I', s0, 0)[0] == F2FS_MAGIC,
         'invalid or disagreeing F2FS superblocks')
    return struct.unpack_from('<Q', s0, 36)[0]


def align_unixnu_bounds(userdata_first, userdata_last, last_usable, target_unixnu_gib):
    """Compute contiguous 1 MiB-aligned bounds keeping `userdata_first` strictly unchanged."""
    need(MIN_UNIXNU_GIB <= target_unixnu_gib <= MAX_UNIXNU_GIB,
         f'macOS 分区目标容量 {target_unixnu_gib} GiB 超出范围 {MIN_UNIXNU_GIB}–{MAX_UNIXNU_GIB} GiB')
    # Align end of userdata down to 1 MiB boundary so unixnu starts on an exact 1 MiB / 4 KiB LBA.
    align_lbas = ALIGN_BYTES // SECTOR
    desired_unixnu_lbas = target_unixnu_gib * GIB // SECTOR
    raw_start = last_usable + 1 - desired_unixnu_lbas
    unixnu_first = (raw_start // align_lbas) * align_lbas
    new_userdata_last = unixnu_first - 1
    need(userdata_first < new_userdata_last < unixnu_first <= last_usable, 'calculated partition bounds overflow')
    return new_userdata_last, unixnu_first, last_usable


def compute_macos_breakdown(unixnu_bytes, image_bytes=18579000000, reserve_bytes=system.RESERVE):
    """Break `unixnu` total size into read-only system + reserve and writable APFS Data volume."""
    sys_and_reserve_bytes = image_bytes + system.GUARD * system.BLOCK + reserve_bytes
    sys_and_reserve_gib = -(-sys_and_reserve_bytes // GIB)
    data_gib = system.largest_seed(unixnu_bytes, image_bytes)
    return {
        'unixnu_gib': unixnu_bytes // GIB,
        'unixnu_bytes': unixnu_bytes,
        'system_and_reserve_bytes': sys_and_reserve_bytes,
        'system_and_reserve_gib': sys_and_reserve_gib,
        'data_gib': data_gib,
    }


@dataclass
class Inspection:
    disk_path: str
    userdata_node: str
    userdata_first_lba: int
    userdata_last_lba: int
    last_usable_lba: int
    userdata_bytes: int
    f2fs_used_bytes: int
    f2fs_blocks: int
    mode: str
    receipt_valid: bool
    receipt_error: str
    receipt_data: dict | None
    f2fs_ko_present: bool
    f2fs_shrink_bin: str | None
    fsck_f2fs_bin: str | None
    dm_device: str | None


@dataclass
class Plan:
    disk_path: str
    userdata_node: str
    mode: str
    target_unixnu_gib: int
    userdata_first_lba: int
    old_userdata_last_lba: int
    new_userdata_last_lba: int
    unixnu_first_lba: int
    unixnu_last_lba: int
    sector_bytes: int
    android_total_after_bytes: int
    android_free_after_bytes: int
    macos_system_reserve_gib: int
    macos_data_gib: int
    head_8k_sha256: str
    f2fs_blocks_before: int

    def summary_lines(self):
        return [
            f'模式: {"明文 F2FS 在线/离线缩容 (模式 1)" if self.mode == "mode1_plain_f2fs" else "加密态凭证分割 GPT (模式 2)"}',
            f'userdata 起始 LBA: {self.userdata_first_lba}（严格保持不变）',
            f'userdata 结束 LBA: {self.old_userdata_last_lba} -> {self.new_userdata_last_lba}（{self.android_total_after_bytes / GIB:.2f} GiB）',
            f'原安卓缩容后预计可用: {self.android_free_after_bytes / GIB:.2f} GiB（安全下限 >= {MIN_ANDROID_FREE_AFTER_GIB} GiB）',
            f'新建 unixnu LBA: {self.unixnu_first_lba}..{self.unixnu_last_lba}（{(self.unixnu_last_lba - self.unixnu_first_lba + 1) * SECTOR / GIB:.2f} GiB）',
            f'macOS 分区构成: 只读系统卷与预留约 {self.macos_system_reserve_gib} GiB + 可写 APFS Data 卷约 {self.macos_data_gib} GiB',
            f'userdata 前 8 KiB SHA-256: {self.head_8k_sha256[:16]}…',
        ]


def inspect(
    disk_path,
    userdata_node,
    f2fs_used_bytes,
    *,
    f2fs_blocks=None,
    receipt_path=RECEIPT_PATH,
    f2fs_ko_path=DEFAULT_F2FS_KO,
    f2fs_shrink_bin=None,
    fsck_f2fs_bin=None,
):
    """Read-only inspection phase: never modifies GPT, userdata, or receipt."""
    storage = disk.Storage(disk_path)
    need(storage.userdata is not None, '找不到 userdata 分区（仅支持无损双系统）')
    need(storage.macos is None, f'已存在独立分区 {storage.macos.name if storage.macos else ""}，无需重复缩容')
    part = storage.userdata
    mode = detect_userdata_mode(userdata_node)
    if f2fs_blocks is None and mode == 'mode1_plain_f2fs':
        try:
            f2fs_blocks = read_f2fs_super_blocks(userdata_node)
        except Refused:
            f2fs_blocks = part.bytes // 4096
    elif f2fs_blocks is None:
        f2fs_blocks = part.bytes // 4096

    rec_valid, rec_err, rec_data = False, '', None
    if mode == 'mode2_encrypted':
        try:
            rec_data = validate_receipt(receipt_path, userdata_node, part, storage.table.last_usable)
            rec_valid = True
        except Refused as exc:
            rec_err = str(exc)

    shrink_bin = f2fs_shrink_bin or shutil.which('f2fs-shrink') or (DEFAULT_F2FS_SHRINK if Path(DEFAULT_F2FS_SHRINK).is_file() else None)
    fsck_bin = fsck_f2fs_bin or shutil.which('fsck.f2fs')
    return Inspection(
        disk_path=str(disk_path),
        userdata_node=str(userdata_node),
        userdata_first_lba=part.first,
        userdata_last_lba=part.last,
        last_usable_lba=storage.table.last_usable,
        userdata_bytes=part.bytes,
        f2fs_used_bytes=int(f2fs_used_bytes),
        f2fs_blocks=int(f2fs_blocks),
        mode=mode,
        receipt_valid=rec_valid,
        receipt_error=rec_err,
        receipt_data=rec_data,
        f2fs_ko_present=Path(f2fs_ko_path).is_file(),
        f2fs_shrink_bin=shrink_bin,
        fsck_f2fs_bin=fsck_bin,
        dm_device=disk.find_dm_for_partition(userdata_node),
    )


def plan(
    inspection,
    target_unixnu_gib=DEFAULT_UNIXNU_GIB,
    *,
    image_bytes=18579000000,
    reserve_bytes=system.RESERVE,
    receipt_path=RECEIPT_PATH,
):
    """Read-only planning phase: checks slider range, Android >= 20 GiB free floor, and Mode 2 receipt."""
    target_gib = int(target_unixnu_gib)
    new_u_last, unixnu_first, unixnu_last = align_unixnu_bounds(
        inspection.userdata_first_lba,
        inspection.userdata_last_lba,
        inspection.last_usable_lba,
        target_gib,
    )
    android_total_after = (new_u_last - inspection.userdata_first_lba + 1) * SECTOR
    android_free_after = android_total_after - inspection.f2fs_used_bytes
    need(
        android_free_after >= MIN_ANDROID_FREE_AFTER_GIB * GIB,
        f'缩容后原安卓剩余空间仅 {android_free_after / GIB:.2f} GiB，低于安全保底 {MIN_ANDROID_FREE_AFTER_GIB} GiB，禁止继续',
    )
    unixnu_bytes = (unixnu_last - unixnu_first + 1) * SECTOR
    breakdown = compute_macos_breakdown(unixnu_bytes, image_bytes=image_bytes, reserve_bytes=reserve_bytes)
    need(breakdown['data_gib'] >= 12, f'macOS 可写 Data 卷仅 {breakdown["data_gib"]} GiB，不足 12 GiB 下限')

    if inspection.mode == 'mode2_encrypted':
        storage = disk.Storage(inspection.disk_path)
        rec = validate_receipt(
            receipt_path,
            inspection.userdata_node,
            storage.userdata,
            storage.table.last_usable,
            expected_target_gib=target_gib,
        )
        need(rec['new_last_lba'] == new_u_last and rec['unixnu_first_lba'] == unixnu_first,
             '计划边界与缩容校验凭证记录不一致，硬拦截禁止修改 GPT')

    head_sha = compact_head_sha256(inspection.userdata_node, HEAD_DIGEST_BYTES)
    return Plan(
        disk_path=inspection.disk_path,
        userdata_node=inspection.userdata_node,
        mode=inspection.mode,
        target_unixnu_gib=target_gib,
        userdata_first_lba=inspection.userdata_first_lba,
        old_userdata_last_lba=inspection.userdata_last_lba,
        new_userdata_last_lba=new_u_last,
        unixnu_first_lba=unixnu_first,
        unixnu_last_lba=unixnu_last,
        sector_bytes=SECTOR,
        android_total_after_bytes=android_total_after,
        android_free_after_bytes=android_free_after,
        macos_system_reserve_gib=breakdown['system_and_reserve_gib'],
        macos_data_gib=breakdown['data_gib'],
        head_8k_sha256=head_sha,
        f2fs_blocks_before=inspection.f2fs_blocks,
    )


def verify(disk_path, plan_obj):
    """Verify both GPT copies, alignment, zero overlap, immutable userdata.first, and unixnu presence."""
    storage = disk.Storage(disk_path)
    need(storage.userdata is not None and storage.unixnu is not None, 'verify failed: missing userdata or unixnu')
    need(storage.legacy_macos is None, 'verify failed: unexpected legacy macos partition present')
    need(storage.userdata.first == plan_obj.userdata_first_lba, 'verify failed: userdata first_lba changed!')
    need(storage.userdata.last == plan_obj.new_userdata_last_lba, 'verify failed: userdata last_lba mismatch')
    need(storage.unixnu.first == plan_obj.unixnu_first_lba, 'verify failed: unixnu first_lba mismatch')
    need(storage.unixnu.last == plan_obj.unixnu_last_lba, 'verify failed: unixnu last_lba mismatch')
    need(storage.userdata.last + 1 == storage.unixnu.first, 'verify failed: gap or overlap between userdata and unixnu')
    need((storage.unixnu.first * SECTOR) % ALIGN_BYTES == 0, 'verify failed: unixnu start is not 1 MiB aligned')
    return True


def _ensure_f2fs_driver(f2fs_ko_path=DEFAULT_F2FS_KO):
    if 'f2fs' in Path('/proc/filesystems').read_text():
        return
    ko = Path(f2fs_ko_path)
    need(ko.is_file(), f'当前内核未内置 F2FS 且缺少 {ko} 模块，无法执行模式 1 在线缩容')
    res = subprocess.run(['insmod', str(ko)], capture_output=True, text=True)
    need(res.returncode == 0, f'加载 f2fs.ko 失败: {res.stderr.strip() or res.stdout.strip()}')


def _run_mode1_default(plan_obj, *, log_fn=lambda msg: None, f2fs_ko_path=DEFAULT_F2FS_KO):
    """Default Mode 1 executor: mount F2FS -> f2fs-shrink (F2FS_IOC_RESIZE_FS) -> umount -> fsck.f2fs."""
    _ensure_f2fs_driver(f2fs_ko_path)
    shrink_bin = shutil.which('f2fs-shrink') or DEFAULT_F2FS_SHRINK
    need(Path(shrink_bin).is_file(), f'缺少 f2fs-shrink 二进制工具 ({shrink_bin})')
    fsck_bin = shutil.which('fsck.f2fs')
    need(fsck_bin is not None, '缺少 fsck.f2fs 校验工具')

    new_bytes = (plan_obj.new_userdata_last_lba - plan_obj.userdata_first_lba + 1) * SECTOR
    limit_blocks = new_bytes // 4096
    old_bytes = (plan_obj.old_userdata_last_lba - plan_obj.userdata_first_lba + 1) * SECTOR
    before_blocks = read_f2fs_super_blocks(plan_obj.userdata_node)

    with tempfile.TemporaryDirectory(prefix='unixnu-f2fs-') as mnt:
        log_fn(f'挂载明文 F2FS {plan_obj.userdata_node} -> {mnt}')
        subprocess.run(['mount', '-t', 'f2fs', plan_obj.userdata_node, mnt], check=True)
        try:
            log_fn(f'执行 f2fs-shrink shrink ({before_blocks} -> <= {limit_blocks} blocks)')
            subprocess.run(
                [shrink_bin, 'shrink', plan_obj.userdata_node, str(old_bytes), str(before_blocks), str(limit_blocks)],
                check=True,
            )
        finally:
            log_fn(f'卸载 {mnt}')
            subprocess.run(['umount', mnt], check=True)
    log_fn('执行 fsck.f2fs 只读完整性校验')
    subprocess.run([fsck_bin, '-n', plan_obj.userdata_node], check=True)
    after_blocks = read_f2fs_super_blocks(plan_obj.userdata_node)
    need(after_blocks <= limit_blocks, f'缩容后 F2FS 块数仍超限: {after_blocks} > {limit_blocks}')
    return after_blocks


def apply(
    plan_obj,
    *,
    confirmed_hold_ms,
    battery,
    receipt_path=RECEIPT_PATH,
    consumed_path=None,
    mode1_runner=None,
    f2fs_ko_path=DEFAULT_F2FS_KO,
    log_fn=lambda msg: None,
):
    """Commit phase: requires 2-second hold confirmation, battery gate, and re-verified GPT/receipt before writing."""
    check_battery_gate(battery)
    need(int(confirmed_hold_ms) >= HOLD_CONFIRM_MS, f'未按住确认按钮满 {HOLD_CONFIRM_MS} ms，已取消写入')
    need(plan_obj.android_free_after_bytes >= MIN_ANDROID_FREE_AFTER_GIB * GIB,
         f'缩容后原安卓剩余空间不足 {MIN_ANDROID_FREE_AFTER_GIB} GiB')

    storage = disk.Storage(plan_obj.disk_path)
    need(storage.userdata is not None and storage.macos is None, '分区表状态已变化，中止写入')
    need(storage.userdata.first == plan_obj.userdata_first_lba, 'userdata 起始 LBA 与预演不一致，硬拦截')
    need(storage.userdata.last == plan_obj.old_userdata_last_lba, 'userdata 原结束 LBA 与预演不一致，硬拦截')

    if plan_obj.mode == 'mode1_plain_f2fs':
        log_fn('模式 1：开始执行 F2FS 无损缩容与 fsck 校验')
        runner = mode1_runner or (lambda p: _run_mode1_default(p, log_fn=log_fn, f2fs_ko_path=f2fs_ko_path))
        after_blocks = runner(plan_obj)
        new_bytes = (plan_obj.new_userdata_last_lba - plan_obj.userdata_first_lba + 1) * SECTOR
        need(after_blocks * 4096 <= new_bytes, 'F2FS 缩容后块数超过新 userdata 容量，中止 GPT 修改')
    elif plan_obj.mode == 'mode2_encrypted':
        log_fn('模式 2：复核 /metadata 缩容校验凭证与前 8 KiB 哈希')
        rec = validate_receipt(
            receipt_path,
            plan_obj.userdata_node,
            storage.userdata,
            storage.table.last_usable,
            expected_target_gib=plan_obj.target_unixnu_gib,
        )
        need(rec['new_last_lba'] == plan_obj.new_userdata_last_lba and rec['unixnu_first_lba'] == plan_obj.unixnu_first_lba,
             '凭证边界与当前计划不一致，硬拦截禁止写入 GPT')
    else:
        raise Refused(f'unknown shrink mode: {plan_obj.mode}')

    log_fn('原子写入备份 GPT 与主 GPT（userdata 起始 LBA 保持不变）')
    entries = storage.lossless_split_entries(
        plan_obj.new_userdata_last_lba,
        plan_obj.unixnu_first_lba,
        plan_obj.unixnu_last_lba,
        partition_name='unixnu',
    )
    storage.apply(entries)
    log_fn('回读校验新 GPT 边界与 CRC32')
    verify(plan_obj.disk_path, plan_obj)

    if plan_obj.mode == 'mode2_encrypted':
        consumed = consume_receipt(receipt_path, consumed_path=consumed_path)
        log_fn(f'模式 2 校验凭证已标记消费并归档至 {consumed}')
    log_fn('无损双系统分区完成')
    return {'status': 'verified', 'mode': plan_obj.mode, 'unixnu_gib': plan_obj.target_unixnu_gib, 'receipt': asdict(plan_obj)}
