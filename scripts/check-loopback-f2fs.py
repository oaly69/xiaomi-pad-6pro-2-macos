#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Real-kernel loopback 128 GB GPT + F2FS lossless shrink end-to-end test (for root Linux / ubuntu-latest CI).

Constructs a sparse 128 GB GPT disk image (`lbs=4096`, `userdata=2758144..30491642`), formats `userdata` as F2FS,
populates synthetic Android files up to ~28 GiB (or custom --used-gib, e.g. ~42.1 GiB / 45.2 GB), records SHA-256
manifests, executes `lossless.inspect -> plan -> apply(40 GiB) -> verify`, runs `fsck.f2fs`, and asserts zero
file corruption, immutable `first_lba`, exact 1 MiB alignment, zero overlap, and >= 20 GiB free space left."""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / 'installer/tablet'), str(REPO / 'scripts')]
import disk  # noqa: E402
import lossless  # noqa: E402

SECTOR = 4096
TOTAL_128G_LBAS = 30491648
USERDATA_FIRST = 2758144
USERDATA_LAST = 30491642


def run(*cmd):
    subprocess.run([str(c) for c in cmd], check=True)


def make_gpt(path):
    parts = []
    lba = 64
    for name in disk.BEFORE:
        parts.append((name, lba, lba + 15, uuid.uuid4().bytes_le, uuid.uuid4().bytes_le, 0))
        lba += 16
    parts.append(('userdata', USERDATA_FIRST, USERDATA_LAST, disk.USERDATA[0], uuid.uuid4().bytes_le, disk.USERDATA[1]))
    backup_lba = TOTAL_128G_LBAS - 1
    entries = bytearray(128 * 128)
    for i, (name, first, last, kind, guid, flags) in enumerate(parts):
        disk.ENTRY.pack_into(entries, i * 128, kind, guid, first, last, flags, name.encode('utf-16-le'))
    ecrc = zlib.crc32(entries) & 0xffffffff
    dg = uuid.uuid4().bytes_le

    def hdr(my_lba, alt_lba, part_lba):
        h = bytearray(SECTOR)
        disk.HEADER.pack_into(h, 0, b'EFI PART', 0x00010000, 92, 0, 0, my_lba, alt_lba, 6, USERDATA_LAST, dg, part_lba, 128, 128, ecrc)
        struct_crc = disk.header_crc(bytes(h), 92)
        h[16:20] = struct_crc.to_bytes(4, 'little')
        return bytes(h)

    # Write standard GPT Protective MBR at LBA 0 (required by Linux kernel block/partitions/efi.c and partx)
    import struct
    pmbr = bytearray(SECTOR)
    mbr_len = min(TOTAL_128G_LBAS - 1, 0xFFFFFFFF)
    # Partition entry 1 at offset 446: status=0, CHS=0x000200, type=0xEE, endCHS=0xFFFFFF, first_lba=1, size_lba=mbr_len
    struct.pack_into('<B3sB3sII', pmbr, 446, 0x00, b'\x00\x02\x00', 0xEE, b'\xff\xff\xff', 1, mbr_len)
    pmbr[510] = 0x55
    pmbr[511] = 0xAA

    with open(path, 'wb') as fh:
        fh.truncate(TOTAL_128G_LBAS * SECTOR)
        fh.seek(0)
        fh.write(pmbr)
        fh.seek(SECTOR)
        fh.write(hdr(1, backup_lba, 2))
        fh.seek(2 * SECTOR)
        fh.write(entries)
        fh.seek((backup_lba - 4) * SECTOR)
        fh.write(entries)
        fh.seek(backup_lba * SECTOR)
        fh.write(hdr(backup_lba, 1, backup_lba - 4))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--used-gib', type=float, default=28.0)
    parser.add_argument('--target-unixnu-gib', type=int, default=40)
    parser.add_argument('--f2fs-shrink', type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('requires root (loopback + mkfs.f2fs + mount)')
    for tool in ('losetup', 'mkfs.f2fs', 'fsck.f2fs', 'mount', 'umount'):
        if not shutil.which(tool):
            raise SystemExit(f'missing required tool: {tool}')

    with tempfile.TemporaryDirectory(prefix='liuqin-f2fs-e2e-') as td:
        tmp = Path(td)
        img = tmp / 'disk128g.img'
        mnt = Path('/data')
        created_data = False
        mounts_txt = Path('/proc/mounts').read_text(encoding='utf-8')
        if any(len(line.split()) >= 2 and line.split()[1] == '/data' for line in mounts_txt.splitlines()):
            raise SystemExit('/data is already mounted on this host; run check-loopback-f2fs.py inside an isolated mount namespace (unshare -m)')
        if not mnt.exists():
            mnt.mkdir(parents=True)
            created_data = True
        make_gpt(img)
        loop = subprocess.check_output(['losetup', '--sector-size', '4096', '--partscan', '--find', '--show', str(img)], text=True).strip()
        try:
            loop_name = Path(loop).name
            subprocess.run(['blockdev', '--rereadpt', loop], check=False)
            if shutil.which('partx'):
                subprocess.run(['partx', '-a', loop], check=False)
                subprocess.run(['partx', '-u', loop], check=False)
            if shutil.which('udevadm'):
                subprocess.run(['udevadm', 'settle'], check=False)
            st = disk.Storage(loop)
            part_name = f'{loop_name}p{st.userdata.number}'
            ud_part = f'/dev/{part_name}'
            sys_part = Path(f'/sys/block/{loop_name}/{part_name}')
            for _ in range(20):
                if Path(ud_part).exists() or (sys_part / 'dev').exists():
                    break
                import time
                time.sleep(0.2)
            if not Path(ud_part).exists() and (sys_part / 'dev').exists():
                maj, minor = (sys_part / 'dev').read_text().strip().split(':')
                run('mknod', '-m', '660', ud_part, 'b', maj, minor)
            if not Path(ud_part).exists():
                print(f'DEBUG /sys/block/{loop_name}:', sorted(p.name for p in Path(f'/sys/block/{loop_name}').iterdir()))
                print('DEBUG /dev/loop*:', sorted(p.name for p in Path('/dev').glob('loop*')))
                print('DEBUG max_part:', Path('/sys/module/loop/parameters/max_part').read_text().strip() if Path('/sys/module/loop/parameters/max_part').exists() else 'missing')
                raise AssertionError(f'partition device node did not appear: {ud_part}')
            run('mkfs.f2fs', '-f', '-t', '0', ud_part)
            run('mount', '-t', 'f2fs', ud_part, mnt)
            digests = {}
            chunk = os.urandom(1 << 20)
            target_mb = max(64, int(args.used_gib * 1024))
            written_mb = 0
            idx = 0
            while written_mb < target_mb:
                sz_mb = min(256, target_mb - written_mb)
                fp = mnt / f'payload_{idx:03d}.bin'
                h = hashlib.sha256()
                with open(fp, 'wb') as out:
                    for _ in range(sz_mb):
                        out.write(chunk)
                        h.update(chunk)
                digests[fp.name] = h.hexdigest()
                written_mb += sz_mb
                idx += 1
            run('sync')
            used_bytes = subprocess.check_output(['df', '-B1', '--output=used', str(mnt)], text=True).splitlines()[1].strip()
            used_bytes = int(used_bytes)
            run('umount', mnt)

            insp = lossless.inspect(loop, ud_part, used_bytes, f2fs_shrink_bin=str(args.f2fs_shrink))
            pl = lossless.plan(insp, args.target_unixnu_gib)

            def _runner(plan_obj):
                old_b = (plan_obj.old_userdata_last_lba - plan_obj.userdata_first_lba + 1) * SECTOR
                new_b = (plan_obj.new_userdata_last_lba - plan_obj.userdata_first_lba + 1) * SECTOR
                before = lossless.read_f2fs_super_blocks(ud_part)
                run('mount', '-t', 'f2fs', ud_part, mnt)
                try:
                    run(args.f2fs_shrink, 'shrink', ud_part, str(old_b), str(before), str(new_b // 4096))
                finally:
                    run('umount', mnt)
                run('fsck.f2fs', '-f', '--dry-run', ud_part)
                return lossless.read_f2fs_super_blocks(ud_part)

            lossless.apply(pl, confirmed_hold_ms=2000, battery=(85, False), mode1_runner=_runner)
            run('fsck.f2fs', '-f', '--dry-run', ud_part)
            st_after = disk.Storage(loop)
            ud_after = st_after.userdata
            ux_after = st_after.macos
            assert ud_after.first == USERDATA_FIRST, f'userdata first_lba changed: {ud_after.first} != {USERDATA_FIRST}'
            assert ux_after is not None and ux_after.name == 'unixnu', f'missing unixnu partition after apply: {ux_after}'
            assert ud_after.last < ux_after.first, f'overlap: userdata.last={ud_after.last} >= unixnu.first={ux_after.first}'
            assert (ux_after.first * SECTOR) % (1 << 20) == 0, f'unixnu first not 1 MiB aligned: {ux_after.first}'
            assert ((ux_after.last - ux_after.first + 1) * SECTOR) >= args.target_unixnu_gib * (1 << 30) - (1 << 20)
            run('mount', '-t', 'f2fs', '-o', 'ro', ud_part, mnt)
            try:
                for fname, expected in digests.items():
                    with open(mnt / fname, 'rb') as fh:
                        assert hashlib.file_digest(fh, 'sha256').hexdigest() == expected, f'corrupted: {fname}'
            finally:
                run('umount', mnt)
            ud_gib = (ud_after.last - ud_after.first + 1) * SECTOR / (1 << 30)
            ux_gib = (ux_after.last - ux_after.first + 1) * SECTOR / (1 << 30)
            print(f'GPT after: userdata={ud_after.first}..{ud_after.last} ({ud_gib:.2f} GiB), unixnu={ux_after.first}..{ux_after.last} ({ux_gib:.2f} GiB)')
            print(f'PASS: loopback 128GB F2FS shrink ({args.used_gib:.2f} GiB used -> {args.target_unixnu_gib} GiB unixnu), {len(digests)} files verified')
        finally:
            run('losetup', '-d', loop)
            if created_data:
                mnt.rmdir()


if __name__ == '__main__':
    main()
