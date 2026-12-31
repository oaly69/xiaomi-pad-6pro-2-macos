#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage 4 automated tests for `android-ksu-module/`, `slot_switch.py`, and shared Receipt parity.

Runs completely isolated inside a temporary sandbox directory (zero writes to host /dev, /data, /metadata).
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / 'scripts'), str(REPO / 'installer/tablet')]
import disk  # noqa: E402
import lossless  # noqa: E402
import receipt_contract  # noqa: E402
import slot_switch  # noqa: E402
import importlib.util  # noqa: E402

SECTOR = 4096
TOTAL_128G_LBAS = 30_491_648
USERDATA_FIRST = 2_758_144
USERDATA_LAST = 30_491_642
LAST_USABLE_128G = 30_491_642
KSU_MOD = REPO / 'android-ksu-module'
CTL = KSU_MOD / 'bin/unixnu-ctl.sh'
POST_FS = KSU_MOD / 'post-fs-data.sh'
RECEIPT_SH = KSU_MOD / 'bin/unixnu-receipt.sh'


def _assert_raises(exc_cls, fn, msg):
    try:
        fn()
    except exc_cls:
        return
    raise AssertionError(f'expected {exc_cls.__name__} for {msg}')


def _make_gpt_file(path, total_lbas, parts, *, sparse=False):
    import struct
    entries = bytearray(128 * 128)
    for i, item in enumerate(parts):
        name, first, last = item[:3]
        tguid = item[3] if len(item) > 3 else uuid.uuid4().bytes_le
        uguid = item[4] if len(item) > 4 else uuid.uuid4().bytes_le
        flags = item[5] if len(item) > 5 else 0
        encoded = name.encode('utf-16le')
        entries[i * 128:i * 128 + 16] = tguid
        entries[i * 128 + 16:i * 128 + 32] = uguid
        struct.pack_into('<QQQ', entries, i * 128 + 32, first, last, flags)
        entries[i * 128 + 56:i * 128 + 56 + len(encoded)] = encoded

    entries_lbas = len(entries) // SECTOR
    first_usable = 2 + entries_lbas
    last_usable = total_lbas - entries_lbas - 2
    disk_guid = uuid.uuid4().bytes_le
    entry_crc = zlib.crc32(entries) & 0xffffffff

    def build_hdr(my_lba, alt_lba, ent_lba):
        hdr = bytearray(92)
        hdr[0:8] = b'EFI PART'
        struct.pack_into('<II', hdr, 8, 0x00010000, 92)
        struct.pack_into('<QQQQ', hdr, 24, my_lba, alt_lba, first_usable, last_usable)
        hdr[56:72] = disk_guid
        struct.pack_into('<QIII', hdr, 72, ent_lba, 128, 128, entry_crc)
        struct.pack_into('<I', hdr, 16, zlib.crc32(hdr) & 0xffffffff)
        return bytes(hdr).ljust(SECTOR, b'\x00')

    with open(path, 'wb') as fh:
        if sparse:
            fh.truncate(total_lbas * SECTOR)
        else:
            fh.write(bytes(total_lbas * SECTOR))
        fh.seek(SECTOR)
        fh.write(build_hdr(1, total_lbas - 1, 2))
        fh.write(entries)
        fh.seek((total_lbas - 1 - entries_lbas) * SECTOR)
        fh.write(entries)
        fh.write(build_hdr(total_lbas - 1, 1, total_lbas - 1 - entries_lbas))


def _make_chain_disk(folder, name, specs, active_suffix='_a'):
    img = folder / name
    lba = 64
    gpt_parts = []
    files = {}
    for pname, magic, is_active in specs:
        size_lbas = 4
        flags = (disk.ACTIVE | (disk.SUCCESSFUL if pname.endswith(active_suffix) else 0)) if is_active else 0
        gpt_parts.append((pname, lba, lba + size_lbas - 1, uuid.uuid4().bytes_le, uuid.uuid4().bytes_le, flags))
        pf = folder / f'{name}-{pname}.bin'
        data = bytearray(size_lbas * SECTOR)
        data[0:len(magic)] = magic
        data[100] = 0x5A
        pf.write_bytes(data)
        files[pname] = (str(pf), str(img))
        lba += size_lbas + 4
    _make_gpt_file(img, lba + 64, gpt_parts)
    return img, files


def _write_exec(path, content):
    path.write_text(content, encoding='utf-8')
    path.chmod(0o755)
    return path


def _make_android_boot_img(path, payload_len=8192, magic=b'ANDROID!'):
    data = bytearray(payload_len)
    data[0:len(magic)] = magic
    data[8:12] = (1024).to_bytes(4, 'little')
    data[40:44] = (3).to_bytes(4, 'little')
    data[128:] = os.urandom(payload_len - 128)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _build_sandbox(root, *, current_slot=0, device='liuqin', panel='mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video',
                   mem_kb=7722084, data_free_kb=80_000_000, data_used_kb=29_000_000,
                   meta_free_kb=58_000, bat_pct=78, bat_status='Discharging',
                   bootctl_rc_map=None, vdc_out='200 0 0', vdc_rc=0,
                   shrink_rc=0, probe_blocks=None, boot_part_bytes=4 * 1024 * 1024,
                   corrupt_chain=False, plain_dm_magic=True):
    root.mkdir(parents=True, exist_ok=True)
    bin_dir = root / 'mock_bin'
    by_name = root / 'by-name'
    parts = root / 'parts'
    sys_block = root / 'sys_block'
    bat_dir = root / 'power_supply'
    state_dir = root / 'state'
    meta_dir = root / 'metadata/unixnu_dual_sys'
    backup_root = root / 'backups'
    for d in (bin_dir, by_name, parts, sys_block, bat_dir / 'battery', state_dir, meta_dir, backup_root):
        d.mkdir(parents=True, exist_ok=True)

    # Sparse 128 GB userdata GPT disk + raw userdata head (ciphertext magic) + decrypted dm-41 (plaintext F2FS magic)
    sda_img = parts / 'sda'
    _make_gpt_file(sda_img, TOTAL_128G_LBAS, [('userdata', USERDATA_FIRST, USERDATA_LAST)], sparse=True)
    raw_ud = parts / 'sda35'
    raw_head = bytearray(16384)
    raw_head[1024:1028] = (0x40D22B12).to_bytes(4, 'little')  # factory ciphertext magic
    raw_head[4096:8192] = os.urandom(4096)
    raw_ud.write_bytes(raw_head)
    (by_name / 'userdata').symlink_to(raw_ud)

    dm41 = parts / 'dm-41'
    dm_head = bytearray(16384)
    dm_head[1024:1028] = (0xF2F52010 if plain_dm_magic else 0x11223344).to_bytes(4, 'little')
    dm41.write_bytes(dm_head)
    (sys_block / 'dm-41' / 'slaves').mkdir(parents=True, exist_ok=True)
    (sys_block / 'dm-41' / 'slaves' / 'sda35').symlink_to('../../sda/sda35')

    # Parent disk mapping (no root /sys/class/block/sda/sda35 needed)
    parent_map = root / 'parent_map'
    parent_map.write_text(f'sda35 {sda_img}\n')

    # Chain partitions for both _a and _b
    magics = {'xbl': b'\x7fELF', 'abl': b'\x7fELF', 'tz': b'\x7fELF', 'vendor_boot': b'VNDRBOOT', 'vbmeta': b'AVB0', 'boot': b'ANDROID!'}
    for base in (*slot_switch.DEFAULT_REQUIRED_CHAIN, 'boot'):
        for sfx in ('_a', '_b'):
            pname = f'{base}{sfx}'
            pf = parts / pname
            sz = boot_part_bytes if base == 'boot' else 65536
            buf = bytearray(sz)
            m = magics.get(base, b'OKAY')
            if corrupt_chain and base == 'tz' and sfx == ('_b' if current_slot == 0 else '_a'):
                pass  # leave blank
            else:
                buf[0:len(m)] = m
                buf[64] = 0xAA
            pf.write_bytes(buf)
            (by_name / pname).symlink_to(pf)
    # Optional uefi_a / aop_config_a only (matching real tablet)
    for pname in ('uefi_a', 'aop_config_a'):
        pf = parts / pname
        pf.write_bytes(b'OPT1' + bytes(4092))
        (by_name / pname).symlink_to(pf)

    # Mock battery, meminfo, panel_info, cmdline, fstab, mounts
    (bat_dir / 'battery/type').write_text('Battery\n')
    (bat_dir / 'battery/capacity').write_text(f'{bat_pct}\n')
    (bat_dir / 'battery/status').write_text(f'{bat_status}\n')
    meminfo = root / 'meminfo'
    meminfo.write_text(f'MemTotal:        {mem_kb} kB\n')
    panel_info = root / 'panel_info'
    panel_info.write_text(f'panel_name={panel}\n')
    cmdline = root / 'cmdline'
    cmdline.write_text(f'androidboot.slot_suffix={"_a" if current_slot == 0 else "_b"}\n')
    fstab = root / 'fstab.qcom'
    fstab.write_text('/dev/block/bootdevice/by-name/userdata /data f2fs noatime,fileencryption=aes-256-xts:aes-256-cts:v2+inlinecrypt_optimized+wrappedkey_v0,metadata_encryption=aes-256-xts:wrappedkey_v0,checkpoint=fs wait\n')
    mounts = root / 'mounts'
    mounts.write_text(f'{dm41} /data f2fs rw 0 0\n')

    # Mock bootctl (empty stdout for bool flags matching android.hardware.boot@1.2!)
    bc_log = root / 'bootctl.log'
    rc_map = bootctl_rc_map or {
        'bootable:0': 0, 'successful:0': 0 if current_slot == 0 else 70,
        'bootable:1': 0, 'successful:1': 70 if current_slot == 0 else 0,
    }
    bootctl = _write_exec(bin_dir / 'bootctl', f'''#!/bin/sh
echo "$*" >> "{bc_log}"
case "$1" in
  get-current-slot) echo "{current_slot}"; exit 0 ;;
  is-slot-bootable)
    [ "$2" = "0" ] && exit {rc_map["bootable:0"]}
    [ "$2" = "1" ] && exit {rc_map["bootable:1"]}
    exit 127 ;;
  is-slot-marked-successful)
    [ "$2" = "0" ] && exit {rc_map["successful:0"]}
    [ "$2" = "1" ] && exit {rc_map["successful:1"]}
    exit 127 ;;
  set-active-boot-slot) exit 0 ;;
  mark-boot-successful) exit 99 ;;
  *) exit 127 ;;
esac
''')

    # Mock sgdisk (reject short -p exactly like MIUI 14!)
    sg_log = root / 'sgdisk.log'
    sgdisk = _write_exec(bin_dir / 'sgdisk', f'''#!/bin/sh
echo "$*" >> "{sg_log}"
for a in "$@"; do
  [ "$a" = "-p" ] && {{ echo "ERR: short -p unsupported" >&2; exit 2; }}
done
echo "Disk GPT ok"
exit 0
''')

    # Mock df (returns /data and /metadata sizes)
    _write_exec(bin_dir / 'df', f'''#!/bin/sh
if [ "$2" = "/metadata" ] || [ "$2" = "{root / 'metadata'}" ]; then
  echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
  echo "meta 65536 7536 {meta_free_kb} 12% /metadata"
else
  echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
  echo "data {data_used_kb + data_free_kb} {data_used_kb} {data_free_kb} 27% /data"
fi
''')

    # Mock blockdev
    bd_log = root / 'blockdev.log'
    blockdev = _write_exec(bin_dir / 'blockdev', f'''#!/bin/sh
echo "$*" >> "{bd_log}"
if [ "$1" = "--getsize64" ]; then
  wc -c < "$2" | awk '{{ print $1 }}'
  exit 0
fi
exit 0
''')

    # Mock vdc
    vdc = _write_exec(bin_dir / 'vdc', f'''#!/bin/sh
echo "{vdc_out}"
exit {vdc_rc}
''')

    # Mock f2fs-shrink matching exact UniXNU/scripts/dual_sys/f2fs-shrink.c CLI contract.
    default_blocks = probe_blocks if probe_blocks is not None else 17_248_000
    part_bytes = (USERDATA_LAST - USERDATA_FIRST + 1) * SECTOR
    shrink_bin = _write_exec(bin_dir / 'f2fs-shrink', f'''#!/bin/sh
if [ "$1" = "probe" ] && [ "$#" -eq 2 ]; then
  echo '{{"blocks":{default_blocks},"available_blocks":10000000,"partition_bytes":{part_bytes},"mapped":"{dm41}"}}'
  exit 0
fi
if [ "$1" = "shrink" ] && [ "$#" -eq 5 ]; then
  if [ "{shrink_rc}" -ne 0 ]; then
    echo "STOP: F2FS shrink failed (errno={shrink_rc})" >&2
    exit {shrink_rc}
  fi
  echo "VERIFIED: both F2FS superblocks fit the planned partition"
  exit 0
fi
echo "Usage: f2fs-shrink probe RAW | shrink RAW PART_BYTES OLD_BLOCKS LIMIT_BLOCKS" >&2
exit 2
''')

    env = os.environ.copy()
    env.update({
        'PATH': f'{bin_dir}:{env["PATH"]}',
        'UNIXNU_DATA_ADB': str(state_dir),
        'UNIXNU_METADATA_DIR': str(meta_dir),
        'UNIXNU_BY_NAME': str(by_name),
        'UNIXNU_SYS_BLOCK': str(sys_block),
        'UNIXNU_MOUNTS': str(mounts),
        'UNIXNU_MEMINFO': str(meminfo),
        'UNIXNU_CMDLINE': str(cmdline),
        'UNIXNU_PANEL_INFO': str(panel_info),
        'UNIXNU_FSTAB': str(fstab),
        'UNIXNU_BATTERY_DIR': str(bat_dir),
        'UNIXNU_BACKUP_ROOT': str(backup_root),
        'UNIXNU_DATA_MOUNT': '/data',
        'UNIXNU_META_MOUNT': '/metadata',
        'UNIXNU_BOOTCTL': str(bootctl),
        'UNIXNU_SGDISK': str(sgdisk),
        'UNIXNU_BLOCKDEV': str(blockdev),
        'UNIXNU_VDC': str(vdc),
        'UNIXNU_F2FS_SHRINK': str(shrink_bin),
        'UNIXNU_PARENT_DISK_MAP': str(parent_map),
        'UNIXNU_DEVICE_PROP': device,
        'UNIXNU_SLOT_PROP': '_a' if current_slot == 0 else '_b',
        'UNIXNU_SELINUX_STATUS': 'Enforcing',
        'UNIXNU_NO_REBOOT': '1',
    })
    return env, {
        'sda': sda_img, 'raw_ud': raw_ud, 'dm41': dm41, 'by_name': by_name,
        'state_dir': state_dir, 'meta_dir': meta_dir, 'backup_root': backup_root,
        'bootctl_log': bc_log, 'sgdisk_log': sg_log, 'blockdev_log': bd_log,
    }


def _run_sh(script, args, env, check=False):
    proc = subprocess.run(['sh', str(script), *args], env=env, text=True, capture_output=True)
    if check and proc.returncode != 0:
        raise AssertionError(f'{script} {args} failed rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}')
    return proc


def test_slot_switch_read_and_rollback(tmp):
    sub = tmp / 'slot_rb'
    sub.mkdir()
    chain = list(slot_switch.DEFAULT_REQUIRED_CHAIN)
    magics = {'xbl': b'\x7fELF', 'abl': b'\x7fELF', 'tz': b'\x7fELF', 'vendor_boot': b'VNDRBOOT', 'vbmeta': b'AVB0'}
    nodes = {}
    sdb, sdb_f = _make_chain_disk(sub, 'sdb', [('xbl_a', b'\x7fELF', True), ('xbl_config_a', b'XBLC', True)])
    sdc, sdc_f = _make_chain_disk(sub, 'sdc', [('xbl_b', b'\x7fELF', False), ('xbl_config_b', b'XBLC', False)])
    nodes.update(sdb_f); nodes.update(sdc_f)
    sde_specs = [(f'{b}_a', magics.get(b, b'OKAY'), True) for b in chain if b not in ('xbl', 'xbl_config')]
    sde_specs += [(f'{b}_b', magics.get(b, b'OKAY'), False) for b in chain if b not in ('xbl', 'xbl_config')]
    sde_specs += [('boot_a', b'ANDROID!', True), ('boot_b', b'ANDROID!', False)]
    sde, sde_f = _make_chain_disk(sub, 'sde', sde_specs)
    nodes.update(sde_f)

    orig_sdb = sdb.read_bytes()
    orig_sdc = sdc.read_bytes()
    orig_sde = sde.read_bytes()

    # 1. READ_ATTR fails BEFORE modifying GPT -> disks remain byte-for-byte unchanged
    def bad_read(_bsg, _upiu):
        return 0  # invalid bBootLunEn

    _assert_raises(
        disk.Refused,
        lambda: slot_switch.switch_to_slot('_b', nodes, preserve_android_suffix='_a', read_ioctl_fn=bad_read, ioctl_fn=lambda *a: None),
        'invalid bBootLunEn read',
    )
    assert sdb.read_bytes() == orig_sdb and sdc.read_bytes() == orig_sdc and sde.read_bytes() == orig_sde

    # 2. READ_ATTR returns 1 (valid), WRITE_ATTR raises OSError -> GPT entries AND CRC32 rolled back byte-for-byte!
    seen_opcodes = []

    def good_read(_bsg, upiu):
        seen_opcodes.append(('read', upiu[12]))
        return {'bBootLunEn': 1}

    def fail_write(_bsg, upiu, _lun):
        seen_opcodes.append(('write', upiu[12]))
        raise OSError('simulated SG_IO failure')

    _assert_raises(
        disk.Refused,
        lambda: slot_switch.switch_to_slot('_b', nodes, preserve_android_suffix='_a', read_ioctl_fn=good_read, ioctl_fn=fail_write),
        'WRITE_ATTR failure rollback',
    )
    assert seen_opcodes == [('read', 0x03), ('write', 0x04)]
    assert sdb.read_bytes() == orig_sdb, 'sdb GPT must be rolled back byte-for-byte'
    assert sdc.read_bytes() == orig_sdc, 'sdc GPT must be rolled back byte-for-byte'
    assert sde.read_bytes() == orig_sde, 'sde GPT must be rolled back byte-for-byte'
    print('PASS: test_slot_switch_read_and_rollback')


def test_receipt_contract_and_posix_parity(tmp):
    raw = tmp / 'raw_ud.bin'
    raw.write_bytes(os.urandom(8192))
    head_sha = receipt_contract.compact_head_sha256(raw)
    new_last, ux_first, ux_last = receipt_contract.align_unixnu_bounds(USERDATA_FIRST, USERDATA_LAST, LAST_USABLE_128G, 40)
    f2fs_blocks = (new_last - USERDATA_FIRST + 1)
    free_after = f2fs_blocks * SECTOR - int(27.81 * disk.GIB)
    ts = '2026-12-31T00:00:00+00:00'

    py_rec = lossless.make_receipt(
        userdata_first_lba=USERDATA_FIRST,
        old_last_lba=USERDATA_LAST,
        new_last_lba=new_last,
        target_unixnu_gib=40,
        unixnu_first_lba=ux_first,
        unixnu_last_lba=ux_last,
        f2fs_blocks_after=f2fs_blocks,
        android_free_after_bytes=free_after,
        head_8k_sha256=head_sha,
        created_at=ts,
    )
    env_posix = dict(os.environ, UNIXNU_FORCE_POSIX_RECEIPT='1')
    bounds_p = _run_sh(RECEIPT_SH, ['bounds', str(USERDATA_FIRST), str(USERDATA_LAST), str(LAST_USABLE_128G), '40'], env_posix, check=True)
    assert bounds_p.stdout.strip() == f'{new_last} {ux_first} {ux_last}'

    rec_p = _run_sh(RECEIPT_SH, [
        'make', str(USERDATA_FIRST), str(USERDATA_LAST), str(new_last), '40',
        str(ux_first), str(ux_last), str(f2fs_blocks), str(free_after), head_sha, ts,
    ], env_posix, check=True)
    sh_rec = json.loads(rec_p.stdout)
    assert sh_rec == py_rec, f'POSIX receipt mismatch:\nsh={sh_rec}\npy={py_rec}'

    # Cross-check with Stage 3 installer validate_receipt()
    rec_file = tmp / 'shrink_receipt.json'
    rec_file.write_text(rec_p.stdout, encoding='utf-8')
    fake_part = type('P', (), {'first': USERDATA_FIRST, 'last': USERDATA_LAST})()
    validated = lossless.validate_receipt(rec_file, raw, fake_part, LAST_USABLE_128G, expected_target_gib=40)
    assert validated['crc32'] == py_rec['crc32']
    print('PASS: test_receipt_contract_and_posix_parity')


def test_dynamic_slots_and_bootctl_rcs(tmp):
    for active in (0, 1):
        sub = tmp / f'slot_{active}'
        other = 1 - active
        active_sfx = '_a' if active == 0 else '_b'
        other_sfx = '_b' if active == 0 else '_a'
        env, paths = _build_sandbox(
            sub,
            current_slot=active,
            bootctl_rc_map={'bootable:0': 0, 'successful:0': 0 if active == 0 else 70, 'bootable:1': 0, 'successful:1': 70 if active == 0 else 127},
        )
        pf = json.loads(_run_sh(CTL, ['preflight'], env, check=True).stdout)
        assert pf['slots']['active_suffix'] == active_sfx
        assert pf['slots']['inactive_suffix'] == other_sfx
        if active == 0:
            assert pf['slots']['slot0']['successful'] == 'true' and pf['slots']['slot0']['successful_rc'] == 0
            assert pf['slots']['slot1']['successful'] == 'false' and pf['slots']['slot1']['successful_rc'] == 70
        else:
            assert pf['slots']['slot1']['successful'] == 'error:127' and pf['slots']['slot1']['successful_rc'] == 127

        # Backup -> verify -> flash strictly inactive slot
        bak = json.loads(_run_sh(CTL, ['backup'], env, check=True).stdout)
        assert bak['ok'] is True
        img = sub / 'installer.img'
        img_sha = _make_android_boot_img(img, 8192 + 37)  # non-multiple of 4K/1M to verify exact head -c readback!
        (sub / 'SHA256SUMS').write_text(f'{img_sha}  installer.img\n')

        orig_active_bytes = (paths['by_name'] / f'boot{active_sfx}').read_bytes()
        fl = json.loads(_run_sh(CTL, ['flash-installer', str(img)], env, check=True).stdout)
        assert fl['ok'] is True and fl['flash']['target_slot'] == f'boot{other_sfx}' and fl['flash']['marked_successful'] is False
        assert (paths['by_name'] / f'boot{active_sfx}').read_bytes() == orig_active_bytes, 'ACTIVE slot MUST NEVER be modified'
        assert (paths['by_name'] / f'boot{other_sfx}').read_bytes()[:8192 + 37] == img.read_bytes()

        bc_lines = paths['bootctl_log'].read_text().splitlines()
        assert f'set-active-boot-slot {other}' in bc_lines
        assert not any('mark-boot-successful' in line for line in bc_lines), 'NEVER call mark-boot-successful'
    print('PASS: test_dynamic_slots_and_bootctl_rcs')


def test_seven_hard_gates(tmp):
    cases = [
        ('wrong_device', {'device': 'sheng'}, None, 'good'),
        ('csot_panel', {'panel': 'mdss_dsi_m81_42_02_0b_dualdsi_dsc_lcd_video'}, None, 'good'),
        ('ram_12gb', {'mem_kb': 11_900_000}, None, 'good'),
        ('low_space', {'data_free_kb': 40_000_000}, None, 'good'),
        ('low_battery', {'bat_pct': 35, 'bat_status': 'Discharging'}, None, 'good'),
        ('no_backup', {}, None, 'good_nobackup'),
        ('bad_sha', {}, '0' * 64, 'good'),
        ('oversized_img', {}, None, 'oversized'),
        ('bad_header', {}, None, 'bad_magic'),
    ]
    for name, kw, sha_arg, mode in cases:
        sub = tmp / f'gate_{name}'
        env, paths = _build_sandbox(sub, **kw)
        if mode != 'good_nobackup':
            _run_sh(CTL, ['backup'], env, check=True)
        img = sub / 'installer.img'
        if mode == 'oversized':
            sha = _make_android_boot_img(img, 5 * 1024 * 1024)
        elif mode == 'bad_magic':
            sha = _make_android_boot_img(img, 8192, magic=b'NOTBOOT!')
        else:
            sha = _make_android_boot_img(img, 8192)
        orig_a = (paths['by_name'] / 'boot_a').read_bytes()
        orig_b = (paths['by_name'] / 'boot_b').read_bytes()
        args = ['flash-installer', str(img), sha_arg or sha]
        proc = _run_sh(CTL, args, env, check=False)
        assert proc.returncode != 0, f'gate {name} must fail: stdout={proc.stdout}'
        assert json.loads(proc.stdout)['ok'] is False
        assert (paths['by_name'] / 'boot_a').read_bytes() == orig_a, f'{name} touched boot_a!'
        assert (paths['by_name'] / 'boot_b').read_bytes() == orig_b, f'{name} touched boot_b!'
    print('PASS: test_seven_hard_gates')


def test_post_fs_data_disarm_failopen_and_success(tmp):
    def prepare_scheduled(name, **kw):
        sub = tmp / name
        env, paths = _build_sandbox(sub, **kw)
        _run_sh(CTL, ['backup'], env, check=True)
        img = sub / 'installer.img'
        sha = _make_android_boot_img(img, 8192)
        _run_sh(CTL, ['flash-installer', str(img), sha], env, check=True)
        paths['bootctl_log'].write_text('')  # reset to track only post-fs-data calls
        sch = json.loads(_run_sh(CTL, ['schedule-shrink', '40'], env, check=True).stdout)
        assert sch['ok'] is True and (paths['state_dir'] / 'pending_shrink.json').is_file()
        return env, paths

    # 1. Disarm-Before-Run under simulated crash
    env1, p1 = prepare_scheduled('pfs_crash')
    env1['UNIXNU_SIMULATE_CRASH_AFTER_DISARM'] = '1'
    proc1 = _run_sh(POST_FS, [], env1, check=True)
    assert proc1.returncode == 0
    assert not (p1['state_dir'] / 'pending_shrink.json').exists()
    assert (p1['state_dir'] / 'attempted_shrink.json').is_file()
    assert not (p1['meta_dir'] / 'shrink_receipt.json').exists()
    assert 'set-active-boot-slot' not in p1['bootctl_log'].read_text()

    # 2. Fail-Open on f2fs-shrink -EBUSY (16)
    env2, p2 = prepare_scheduled('pfs_ebusy', shrink_rc=16)
    proc2 = _run_sh(POST_FS, [], env2, check=True)
    assert proc2.returncode == 0
    assert not (p2['meta_dir'] / 'shrink_receipt.json').exists()
    res2 = json.loads((p2['state_dir'] / 'last_shrink_result.json').read_text())
    assert res2['status'] == 'fail_open' and res2['rc'] == 16 and res2['receipt_written'] is False and res2['slot_switched'] is False
    assert 'set-active-boot-slot' not in p2['bootctl_log'].read_text()

    # 3. Fail-Open on active OTA checkpoint
    env3, p3 = prepare_scheduled('pfs_ota', vdc_out='200 0 1')
    _run_sh(POST_FS, [], env3, check=True)
    assert not (p3['meta_dir'] / 'shrink_receipt.json').exists()
    assert json.loads((p3['state_dir'] / 'last_shrink_result.json').read_text())['status'] == 'fail_open'

    # 4. Success path with PURE POSIX receipt builder -> validate directly via Stage 3 lossless.validate_receipt()!
    env4, p4 = prepare_scheduled('pfs_ok', shrink_rc=0, probe_blocks=17_000_000)
    env4['UNIXNU_FORCE_POSIX_RECEIPT'] = '1'
    _run_sh(POST_FS, [], env4, check=True)
    rec_path = p4['meta_dir'] / 'shrink_receipt.json'
    assert rec_path.is_file()
    assert (p4['state_dir'] / 'pending_shrink.json').exists() is False
    bc_lines = p4['bootctl_log'].read_text().splitlines()
    assert 'set-active-boot-slot 1' in bc_lines
    assert not any('mark-boot-successful' in line for line in bc_lines)
    assert '--flushbufs' in p4['blockdev_log'].read_text()
    fake_part = type('P', (), {'first': USERDATA_FIRST, 'last': USERDATA_LAST})()
    validated = lossless.validate_receipt(rec_path, p4['raw_ud'], fake_part, LAST_USABLE_128G, expected_target_gib=40)
    assert validated['f2fs_blocks_after'] == 17_000_000
    res4 = json.loads((p4['state_dir'] / 'last_shrink_result.json').read_text())
    assert 'shrink_start' in res4 and 'shrink_end' in res4 and 'elapsed_sec' in res4

    # 5. bootctl unavailable/fails AFTER shrink succeeds -> Receipt MUST be preserved with manual switch notice
    env5, p5 = prepare_scheduled('pfs_hal_delay', shrink_rc=0, probe_blocks=17_000_000)
    env5['UNIXNU_BOOTCTL'] = str(tmp / 'nonexistent-bootctl')
    _run_sh(POST_FS, [], env5, check=True)
    assert (p5['meta_dir'] / 'shrink_receipt.json').is_file(), 'verified receipt must be preserved when bootctl fails'
    res5 = json.loads((p5['state_dir'] / 'last_shrink_result.json').read_text())
    assert res5['status'] == 'receipt_ready_manual_switch' and res5['slot_switched'] is False
    print('PASS: test_post_fs_data_disarm_failopen_and_success')


def test_packaging_and_static_checks(tmp):
    spec = importlib.util.spec_from_file_location('build_ksu_module', REPO / 'scripts/build-ksu-module.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out_zip = tmp / 'liuqin-macos-ksu-companion.zip'
    res = mod.build_zip(out_zip)
    assert out_zip.is_file() and res['f2fs_shrink_injected'] is False
    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        for req in (
            'module.prop', 'customize.sh', 'service.sh', 'post-fs-data.sh',
            'bin/unixnu-env.sh', 'bin/unixnu-receipt.sh', 'bin/unixnu-ctl.sh',
            'bin/receipt_contract.py', 'bin/liuqin_8g_tianma_lossless.toml',
            'bin/slot_switch.py', 'bin/disk.py',
            'webroot/index.html', 'webroot/app.css', 'webroot/app.js',
        ):
            assert req in names, f'missing {req} in module zip'
        assert zf.read('bin/receipt_contract.py') == (REPO / 'scripts/receipt_contract.py').read_bytes()
        assert 'bin/f2fs-shrink' not in names

    # sh -n on all module shell scripts
    for sh_file in sorted(KSU_MOD.rglob('*.sh')):
        subprocess.run(['sh', '-n', str(sh_file)], check=True)
    # node --check on WebUI JS (if node present)
    if shutil.which('node'):
        subprocess.run(['node', '--check', str(KSU_MOD / 'webroot/app.js')], check=True)

    # Zero CDN links in WebUI HTML/CSS/JS + local references resolve
    html = (KSU_MOD / 'webroot/index.html').read_text(encoding='utf-8')
    css = (KSU_MOD / 'webroot/app.css').read_text(encoding='utf-8')
    js = (KSU_MOD / 'webroot/app.js').read_text(encoding='utf-8')
    for content in (html, css, js):
        assert 'http://' not in content and 'https://' not in content, 'WebUI must be 100% offline with zero CDN links'
    for ref in re.findall(r'(?:src|href)="(\./[^"]+)"', html):
        assert (KSU_MOD / 'webroot' / ref[2:]).is_file(), f'missing WebUI ref {ref}'

    # Literal contract assertions required across Stage 3/4/5
    ss_txt = (REPO / 'installer/tablet/slot_switch.py').read_text(encoding='utf-8')
    assert "b'AVB0'" in ss_txt and 'AVBO' not in ss_txt, 'slot_switch.py must check exact AVB0 (digit 0)'
    for rel in ('firmware/StartStage/start.c', 'installer/init', 'installer/tablet/setup.py'):
        assert 'liuqin.wish=android' in (REPO / rel).read_text(encoding='utf-8'), f'missing liuqin.wish=android in {rel}'
    env_txt = (KSU_MOD / 'bin/unixnu-env.sh').read_text(encoding='utf-8')
    assert '/data/adb/ksu/bin' in env_txt
    for fn in ('ux_awk', 'ux_gzip', 'ux_od', 'ux_head', 'ux_sha256sum', 'ux_stat', 'ux_sync'):
        assert f'{fn}()' in env_txt, f'missing BusyBox wrapper {fn}'

    # Zero sgdisk -p / hardcoded sda35 / mark-boot-successful calls in runtime scripts
    for p in (*KSU_MOD.rglob('*.sh'),):
        txt = p.read_text(encoding='utf-8')
        assert 'sgdisk -p' not in txt and 'sgdisk" -p' not in txt, f'forbidden sgdisk -p in {p}'
        for line in txt.splitlines():
            s = line.strip()
            if s.startswith('#'):
                continue
            assert 'sda35' not in s, f'hardcoded sda35 in {p}: {s}'
            if 'mark-boot-successful' in s:
                assert 'recovery_hint' in s and 'bootctl' not in s, f'forbidden mark-boot-successful call in {p}: {s}'
    print('PASS: test_packaging_and_static_checks')


def main():
    with tempfile.TemporaryDirectory(prefix='unixnu-stage4-') as td:
        tmp = Path(td)
        test_slot_switch_read_and_rollback(tmp)
        test_receipt_contract_and_posix_parity(tmp)
        test_dynamic_slots_and_bootctl_rcs(tmp)
        test_seven_hard_gates(tmp)
        test_post_fs_data_disarm_failopen_and_success(tmp)
        test_packaging_and_static_checks(tmp)
    print('ALL STAGE 4 KSU COMPANION TESTS PASSED')


if __name__ == '__main__':
    main()
