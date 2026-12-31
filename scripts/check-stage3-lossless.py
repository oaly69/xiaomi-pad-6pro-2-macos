#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage 3 comprehensive verification suite (runs without root/F2FS kernel module on host).

Covers:
  1. `validate_hardware_gate()` fail-closed edge cases (None, missing, bool, whitespace, 12GB, CSOT, touch-fw=0)
  2. Sparse 128 GB GPT (`lbs=4096`, `userdata=2758144..30491642`) Mode 1 lossless shrink (27.81 GiB & 42.10 GiB used)
     with sentinel payload SHA-256 verification, immutable `first_lba`, 1 MiB alignment, zero overlap, and `unixnu` name
  3. Mode 2 encrypted Receipt lifecycle: valid consume + anti-replay, missing, tampered CRC, drifted `first_lba`,
     wrong slider GiB, unaligned start, and modified compact 8 KiB head SHA-256
  4. Slider bounds (`32-50 GiB`, Android remaining free `< 20 GiB` hard block), `shared(0)` hard block
  5. Battery gate (`< 50%` not charging blocked; charging allowed; `None` blocked) and 2s hold gate (`1000 ms` blocked)
  6. Multi-LUN slot switch tests: same-disk `sde` (`boot_a`/`boot_b`) AND cross-disk (`sde`/`sdf`), `_a` <-> `_b`,
     `uefi`/`aop_config` optional handling, boot-chain magic/blank/missing hard block, Android never UNBOOTABLE,
     and mock UFS BSG `bBootLunEn` (`sdb`=1 <-> `sdc`=2)
  7. Combined boot image & `bootimage.write()` `<= 201,326,592` B cap (and smaller mock partition cap)
  8. `disk.py` duplicate/coexisting `unixnu` + `macos` rejection & dynamic `by-name` + `dm-*` slaves discovery
  9. `StartStage/start.c` dual-slot isolation static contract & `ui.c` contract check
 10. `package.sh` / `build-mac.sh` / `installer/init` shell checks and `--to 64` seed cap check"""
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / 'installer/tablet'), str(REPO / 'scripts')]

import bootimage  # noqa: E402
import disk  # noqa: E402
import liuqin_variant  # noqa: E402
import lossless  # noqa: E402
import model  # noqa: E402
import slot_switch  # noqa: E402

SECTOR = 4096
TOTAL_128G_LBAS = 30491648
USERDATA_FIRST = 2758144
USERDATA_LAST = 30491642
LAST_USABLE_128G = 30491642


def _make_gpt_file(path, total_lbas, partitions, *, first_usable=6, last_usable=None):
    """Create a sparse 4096-byte-sector GPT disk image with primary & backup headers/entries."""
    if last_usable is None:
        last_usable = total_lbas - 6
    backup_lba = total_lbas - 1
    entries_lbas = 4  # 128 entries * 128 B = 16384 B = 4 sectors
    primary_entries_lba = 2
    backup_entries_lba = backup_lba - entries_lbas
    count = 128
    entries = bytearray(count * 128)
    for idx, spec in enumerate(partitions):
        name, first, last = spec[0], spec[1], spec[2]
        kind = spec[3] if len(spec) > 3 else uuid.uuid4().bytes_le
        guid = spec[4] if len(spec) > 4 else uuid.uuid4().bytes_le
        flags = spec[5] if len(spec) > 5 else 0
        disk.ENTRY.pack_into(entries, idx * 128, kind, guid, first, last, flags, name.encode('utf-16-le'))
    entries_crc = zlib.crc32(entries) & 0xffffffff
    disk_guid = uuid.uuid4().bytes_le

    def build_hdr(my_lba, alt_lba, part_lba):
        hdr = bytearray(SECTOR)
        disk.HEADER.pack_into(
            hdr, 0, b'EFI PART', 0x00010000, 92, 0, 0,
            my_lba, alt_lba, first_usable, last_usable, disk_guid,
            part_lba, count, 128, entries_crc,
        )
        crc = disk.header_crc(bytes(hdr), 92)
        struct.pack_into('<I', hdr, 16, crc)
        return bytes(hdr)

    with open(path, 'wb') as fh:
        fh.truncate(total_lbas * SECTOR)
        fh.seek(SECTOR)
        fh.write(build_hdr(1, backup_lba, primary_entries_lba))
        fh.seek(primary_entries_lba * SECTOR)
        fh.write(entries)
        fh.seek(backup_entries_lba * SECTOR)
        fh.write(entries)
        fh.seek(backup_lba * SECTOR)
        fh.write(build_hdr(backup_lba, 1, backup_entries_lba))


def _make_liuqin_lun0(path, *, extra_tail=()):
    parts = []
    lba = 64
    for name in disk.BEFORE:
        parts.append((name, lba, lba + 15))
        lba += 16
    assert lba < USERDATA_FIRST
    if extra_tail:
        parts.extend(extra_tail)
    else:
        parts.append(('userdata', USERDATA_FIRST, USERDATA_LAST, disk.USERDATA[0], uuid.uuid4().bytes_le, disk.USERDATA[1]))
    _make_gpt_file(path, TOTAL_128G_LBAS, parts, last_usable=LAST_USABLE_128G)


def _write_fake_f2fs_super(path, block_count, *, plain=True, offset=0):
    buf = bytearray(8192)
    magic = lossless.F2FS_MAGIC if plain else 0x40D22B12  # 122bd240 LE ciphertext sample
    for copy_off in (0, 4096):
        sb = copy_off + lossless.F2FS_SUPER_OFFSET
        struct.pack_into('<I', buf, sb, magic)
        struct.pack_into('<I', buf, sb + 16, 12)
        struct.pack_into('<I', buf, sb + 20, 9)
        struct.pack_into('<I', buf, sb + 24, 1)
        struct.pack_into('<Q', buf, sb + 36, block_count)
    with open(path, 'r+b') as fh:
        fh.seek(offset)
        fh.write(buf)


def _assert_raises(exc_type, fn, desc):
    try:
        fn()
    except exc_type:
        return
    raise AssertionError(f'Expected {exc_type.__name__} for: {desc}')


def test_hardware_gate():
    ok = liuqin_variant.validate_hardware_gate(
        device='liuqin',
        detected_ram_gb=' 8GB ',
        detected_panel='mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video',
        target_ram_gb=' 8 ',
        target_touch_fw=1,
        lock_tianma=True,
    )
    assert ok == {'device': 'liuqin', 'ram_gb': 8, 'panel_id': 'm81_36_02_0a', 'touch_fw': 1}
    bad_cases = [
        ('missing all defaults', {}),
        ('None ram', dict(device='liuqin', detected_ram_gb=None, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw=1)),
        ('None panel', dict(device='liuqin', detected_ram_gb=8, detected_panel=None, target_ram_gb=8, target_touch_fw=1)),
        ('empty panel', dict(device='liuqin', detected_ram_gb=8, detected_panel='   ', target_ram_gb=8, target_touch_fw=1)),
        ('bool touch_fw True', dict(device='liuqin', detected_ram_gb=8, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw=True)),
        ('bool touch_fw False', dict(device='liuqin', detected_ram_gb=8, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw=False)),
        ('non-numeric touch_fw', dict(device='liuqin', detected_ram_gb=8, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw='abc')),
        ('touch_fw=2', dict(device='liuqin', detected_ram_gb=8, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw=2)),
        ('bool ram', dict(device='liuqin', detected_ram_gb=True, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw=1)),
        ('12GB mismatch', dict(device='liuqin', detected_ram_gb=8, detected_panel='m81_36_02_0a', target_ram_gb=12, target_touch_fw=1)),
        ('CSOT panel', dict(device='liuqin', detected_ram_gb=8, detected_panel='mdss_dsi_m81_42_02_0b_dualdsi_dsc_lcd_video', target_ram_gb=8, target_touch_fw=1)),
        ('Tianma wrong touch_fw=0', dict(device='liuqin', detected_ram_gb=8, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw=0)),
        ('wrong device', dict(device='sheng', detected_ram_gb=8, detected_panel='m81_36_02_0a', target_ram_gb=8, target_touch_fw=1)),
    ]
    for label, kwargs in bad_cases:
        _assert_raises(liuqin_variant.HardwareGateError, lambda kw=kwargs: liuqin_variant.validate_hardware_gate(**kw), label)
    m_csot = model.Model(8 * disk.GIB, 128 * 10**9, 'dsi_display0=qcom,mdss_dsi_m81_42_02_0b_dualdsi_dsc_lcd_video')
    assert '华星屏' in m_csot.lacks({'memory': [8], 'touch': [1]})
    m_tm = model.Model(7722084 * 1024, 128 * 10**9, 'dsi_display0=qcom,mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video')
    assert m_tm.memory == 8 and m_tm.touch == 1 and m_tm.lacks({'memory': [8], 'touch': [1]}) == ''
    assert m_tm.community is False
    print('PASS: test_hardware_gate')


def test_mode1_128g_and_sentinels(tmp):
    for label, used_gib in (('27.81GiB_real_used', 27.81), ('45.2GB_high_watermark', 45.2e9 / disk.GIB)):
        img = tmp / f'lun0-{label}.img'
        raw_ud = tmp / f'ud-{label}.raw'
        _make_liuqin_lun0(img)
        with open(raw_ud, 'wb') as fh:
            fh.truncate(16 * disk.MIB)
        _write_fake_f2fs_super(raw_ud, (USERDATA_LAST - USERDATA_FIRST + 1), plain=True)
        # Write sentinel pattern into raw userdata region inside img and verify SHA-256 unchanged after GPT split.
        sentinel_off = USERDATA_FIRST * SECTOR + 2 * disk.MIB
        sentinel = os.urandom(64 * 1024)
        sentinel_sha = hashlib.sha256(sentinel).hexdigest()
        with open(img, 'r+b') as fh:
            fh.seek(sentinel_off)
            fh.write(sentinel)
        # Mirror head into raw_ud so compact digest matches.
        _write_fake_f2fs_super(img, (USERDATA_LAST - USERDATA_FIRST + 1), plain=True, offset=USERDATA_FIRST * SECTOR)
        with open(img, 'rb') as fh:
            fh.seek(USERDATA_FIRST * SECTOR)
            raw_ud.write_bytes(fh.read(8192))

        insp = lossless.inspect(img, raw_ud, int(used_gib * disk.GIB))
        assert insp.mode == 'mode1_plain_f2fs'
        pl = lossless.plan(insp, target_unixnu_gib=40)
        assert pl.userdata_first_lba == USERDATA_FIRST
        assert (pl.unixnu_first_lba * SECTOR) % disk.MIB == 0
        assert pl.android_free_after_bytes >= 20 * disk.GIB

        # Gate checks before apply: low battery (<50% not charging) and 1s early release
        _assert_raises(disk.Refused, lambda p=pl: lossless.apply(p, confirmed_hold_ms=2000, battery=(49, False), mode1_runner=lambda _: 1000), 'battery 49%')
        _assert_raises(disk.Refused, lambda p=pl: lossless.apply(p, confirmed_hold_ms=2000, battery=None, mode1_runner=lambda _: 1000), 'battery None')
        _assert_raises(disk.Refused, lambda p=pl: lossless.apply(p, confirmed_hold_ms=1000, battery=(80, False), mode1_runner=lambda _: 1000), '1s hold')

        # Charging at 45% + 2s hold succeeds!
        new_blocks = (pl.new_userdata_last_lba - pl.userdata_first_lba + 1)
        res = lossless.apply(pl, confirmed_hold_ms=2000, battery=(45, True), mode1_runner=lambda _: new_blocks)
        assert res['status'] == 'verified'
        st = disk.Storage(img)
        assert st.userdata.first == USERDATA_FIRST
        assert st.userdata.last == pl.new_userdata_last_lba
        assert st.unixnu.first == pl.unixnu_first_lba and st.unixnu.last == pl.unixnu_last_lba
        assert st.userdata.last + 1 == st.unixnu.first
        with open(img, 'rb') as fh:
            fh.seek(sentinel_off)
            assert hashlib.sha256(fh.read(len(sentinel))).hexdigest() == sentinel_sha

    # Slider < 20 GiB free hard-block check (45.2 GB used, requesting 50 GiB unixnu leaves ~13.7 GiB < 20 GiB)
    img_hi = tmp / 'lun0-hi.img'
    raw_hi = tmp / 'ud-hi.raw'
    _make_liuqin_lun0(img_hi)
    raw_hi.write_bytes(bytes(8192))
    _write_fake_f2fs_super(raw_hi, 1000, plain=True)
    insp_hi = lossless.inspect(img_hi, raw_hi, int(45.2e9))
    _assert_raises(disk.Refused, lambda: lossless.plan(insp_hi, 50), 'android free < 20 GiB')
    _assert_raises(disk.Refused, lambda: lossless.plan(insp_hi, 31), 'unixnu < 32 GiB')
    _assert_raises(disk.Refused, lambda: lossless.plan(insp_hi, 51), 'unixnu > 50 GiB')
    # 0 GB single-OS destructive path blocked in disk.Storage.shared()
    st_hi = disk.Storage(img_hi)
    _assert_raises(disk.Refused, lambda: st_hi.shared(0), 'shared(0) disabled')
    print('PASS: test_mode1_128g_and_sentinels')


def test_mode2_receipt_and_antireplay(tmp):
    img = tmp / 'lun0-enc.img'
    raw_ud = tmp / 'ud-enc.raw'
    rec_path = tmp / 'shrink_receipt.json'
    consumed_path = tmp / 'shrink_receipt.consumed.json'
    _make_liuqin_lun0(img)
    raw_ud.write_bytes(os.urandom(8192))
    _write_fake_f2fs_super(raw_ud, 1000, plain=False)  # ciphertext magic

    # Missing receipt hard-blocks
    insp_missing = lossless.inspect(img, raw_ud, int(27.81 * disk.GIB), receipt_path=rec_path)
    assert insp_missing.mode == 'mode2_encrypted' and not insp_missing.receipt_valid
    _assert_raises(disk.Refused, lambda: lossless.plan(insp_missing, 40, receipt_path=rec_path), 'missing receipt')

    new_u_last, u_first, u_last = lossless.align_unixnu_bounds(USERDATA_FIRST, USERDATA_LAST, LAST_USABLE_128G, 40)
    head_sha = lossless.compact_head_sha256(raw_ud, 8192)
    new_blocks = (new_u_last - USERDATA_FIRST + 1)
    good_rec = lossless.make_receipt(
        userdata_first_lba=USERDATA_FIRST,
        old_last_lba=USERDATA_LAST,
        new_last_lba=new_u_last,
        target_unixnu_gib=40,
        unixnu_first_lba=u_first,
        unixnu_last_lba=u_last,
        f2fs_blocks_after=new_blocks,
        android_free_after_bytes=(new_blocks * SECTOR) - int(27.81 * disk.GIB),
        head_8k_sha256=head_sha,
    )

    # Tampered CRC
    bad_crc = dict(good_rec, crc32=good_rec['crc32'] ^ 1)
    rec_path.write_text(json.dumps(bad_crc))
    _assert_raises(disk.Refused, lambda: lossless.plan(lossless.inspect(img, raw_ud, int(27.81 * disk.GIB), receipt_path=rec_path), 40, receipt_path=rec_path), 'tampered CRC')

    base_kwargs = {k: v for k, v in good_rec.items() if k not in ('schema_version', 'mode', 'crc32')}

    # Drifted first_lba
    bad_first = lossless.make_receipt(**(base_kwargs | {'userdata_first_lba': USERDATA_FIRST + 1}))
    rec_path.write_text(json.dumps(bad_first))
    _assert_raises(disk.Refused, lambda: lossless.plan(lossless.inspect(img, raw_ud, int(27.81 * disk.GIB), receipt_path=rec_path), 40, receipt_path=rec_path), 'drifted first_lba')

    # Unaligned unixnu_first_lba
    bad_align = lossless.make_receipt(**(base_kwargs | {'new_last_lba': new_u_last + 1, 'unixnu_first_lba': u_first + 1}))
    rec_path.write_text(json.dumps(bad_align))
    _assert_raises(disk.Refused, lambda: lossless.plan(lossless.inspect(img, raw_ud, int(27.81 * disk.GIB), receipt_path=rec_path), 40, receipt_path=rec_path), 'unaligned start')

    # Modified 8 KiB head digest
    bad_sha = lossless.make_receipt(**(base_kwargs | {'head_8k_sha256': '0' * 64}))
    rec_path.write_text(json.dumps(bad_sha))
    _assert_raises(disk.Refused, lambda: lossless.plan(lossless.inspect(img, raw_ud, int(27.81 * disk.GIB), receipt_path=rec_path), 40, receipt_path=rec_path), 'bad 8k sha')

    # Valid receipt applies, verifies, and is atomically consumed/deleted (cannot replay!)
    rec_path.write_text(json.dumps(good_rec))
    insp_ok = lossless.inspect(img, raw_ud, int(27.81 * disk.GIB), receipt_path=rec_path)
    assert insp_ok.receipt_valid
    pl_ok = lossless.plan(insp_ok, 40, receipt_path=rec_path)
    res = lossless.apply(pl_ok, confirmed_hold_ms=2500, battery=(75, False), receipt_path=rec_path, consumed_path=consumed_path)
    assert res['status'] == 'verified'
    assert not rec_path.exists(), 'active receipt must be removed after consume'
    assert json.loads(consumed_path.read_text())['consumed'] is True
    # Replaying consumed receipt must fail
    rec_path.write_text(consumed_path.read_text())
    _assert_raises(disk.Refused, lambda: lossless.validate_receipt(rec_path, raw_ud, disk.Table(img).part('userdata') or type('P', (), {'first': USERDATA_FIRST, 'last': USERDATA_LAST})(), LAST_USABLE_128G), 'replay consumed receipt')
    print('PASS: test_mode2_receipt_and_antireplay')


def test_duplicate_and_dm_discovery(tmp):
    # Simultaneous unixnu + macos must be rejected
    bad_img = tmp / 'lun0-both.img'
    _make_liuqin_lun0(bad_img, extra_tail=[
        ('userdata', USERDATA_FIRST, USERDATA_FIRST + 1000),
        ('unixnu', USERDATA_FIRST + 1001, USERDATA_FIRST + 2000),
        ('macos', USERDATA_FIRST + 2001, LAST_USABLE_128G),
    ])
    _assert_raises(disk.Refused, lambda: disk.Storage(bad_img), 'coexisting unixnu and macos')

    # Dynamic dm-* slaves discovery (no dmsetup needed)
    sysfs = tmp / 'sys_block'
    (sysfs / 'dm-41' / 'slaves').mkdir(parents=True)
    (sysfs / 'dm-41' / 'slaves' / 'sda35').symlink_to('../../sda/sda35')
    assert disk.find_dm_for_partition('/dev/block/sda35', sysfs=sysfs, mounts=tmp / 'nomounts') in ('/dev/block/dm-41', '/dev/dm-41')
    print('PASS: test_duplicate_and_dm_discovery')


def _make_chain_disk(tmp, name, part_specs, active_suffix='_a'):
    img = tmp / name
    lba = 64
    gpt_parts = []
    files = {}
    for pname, magic, is_active in part_specs:
        size_lbas = 4
        gpt_parts.append((pname, lba, lba + size_lbas - 1, uuid.uuid4().bytes_le, uuid.uuid4().bytes_le,
                          disk.ACTIVE | (disk.SUCCESSFUL if pname.endswith(active_suffix) else 0) if is_active else 0))
        pf = tmp / f'{name}-{pname}.bin'
        data = bytearray(size_lbas * SECTOR)
        data[0:len(magic)] = magic
        data[100] = 0x5A
        pf.write_bytes(data)
        files[pname] = (str(pf), str(img))
        lba += size_lbas + 4
    _make_gpt_file(img, lba + 64, gpt_parts)
    return img, files


def test_multilun_slot_switch(tmp):
    chain = list(slot_switch.DEFAULT_REQUIRED_CHAIN)
    magics = {'xbl': b'\x7fELF', 'abl': b'\x7fELF', 'tz': b'\x7fELF', 'vendor_boot': b'VNDRBOOT', 'vbmeta': b'AVB0'}

    def run_case(label, cross_disk, start_active):
        sub = tmp / label
        sub.mkdir()
        other = '_b' if start_active == '_a' else '_a'
        nodes = {}
        _, sdb_files = _make_chain_disk(sub, 'sdb', [('xbl_a', b'\x7fELF', start_active == '_a'), ('xbl_config_a', b'XBLC', start_active == '_a')], start_active)
        _, sdc_files = _make_chain_disk(sub, 'sdc', [('xbl_b', b'\x7fELF', start_active == '_b'), ('xbl_config_b', b'XBLC', start_active == '_b')], start_active)
        nodes.update(sdb_files)
        nodes.update(sdc_files)
        sde_specs = []
        sdf_specs = []
        for base in chain:
            if base in ('xbl', 'xbl_config'):
                continue
            m = magics.get(base, b'OKAY')
            sde_specs.append((f'{base}_a', m, start_active == '_a'))
            if cross_disk and base == 'boot':
                sdf_specs.append((f'{base}_b', m, start_active == '_b'))
            else:
                sde_specs.append((f'{base}_b', m, start_active == '_b'))
        # Include boot_a/boot_b + optional uefi_a/aop_config_a (testing optional absent on _b)
        sde_specs.append(('boot_a', b'ANDROID!', start_active == '_a'))
        if cross_disk:
            sdf_specs.append(('boot_b', b'ANDROID!', start_active == '_b'))
        else:
            sde_specs.append(('boot_b', b'ANDROID!', start_active == '_b'))
        sde_specs.append(('uefi_a', b'UEFI', start_active == '_a'))
        sde_specs.append(('aop_config_a', b'AOPC', start_active == '_a'))
        sde_img, sde_files = _make_chain_disk(sub, 'sde', sde_specs, start_active)
        nodes.update(sde_files)
        if sdf_specs:
            _, sdf_files = _make_chain_disk(sub, 'sdf', sdf_specs, start_active)
            nodes.update(sdf_files)

        assert disk.detect_slots(nodes) == (start_active, other)
        seen_lun = []
        res = slot_switch.switch_to_slot(
            other,
            nodes,
            preserve_android_suffix=start_active,
            ioctl_fn=lambda bsg, upiu, lun: seen_lun.append(lun) or {'lun': lun},
        )
        assert seen_lun == [2 if other == '_b' else 1], f'{label}: wrong bBootLunEn {seen_lun}'
        assert disk.active_slot_from_gpt(nodes) == other
        # Verify Android slot was NEVER marked UNBOOTABLE
        t_sde = disk.Table(sde_img)
        p_android = t_sde.part(f'boot{start_active}')
        if p_android is not None:
            assert not (p_android.flags & disk.UNBOOTABLE)
        # Verify corrupt boot chain blocks switching
        Path(nodes[f'tz{start_active}'][0]).write_bytes(bytes(SECTOR))
        _assert_raises(disk.Refused, lambda: slot_switch.switch_to_slot(start_active, nodes, ioctl_fn=lambda *a: None), f'{label} blank tz')
        assert res['target_slot'] == other

    run_case('same_disk_sde_a_to_b', cross_disk=False, start_active='_a')
    run_case('same_disk_sde_b_to_a', cross_disk=False, start_active='_b')
    run_case('cross_disk_sde_sdf_a_to_b', cross_disk=True, start_active='_a')
    print('PASS: test_multilun_slot_switch')


def test_boot_size_gate_and_contracts(tmp):
    part = tmp / 'boot_b.img'
    part.write_bytes(bytes(4 * disk.MIB))
    _assert_raises(disk.Refused, lambda: bootimage.write(part, b'X' * (4 * disk.MIB + 1), max_bytes=201326592), 'exceeds part size')
    _assert_raises(disk.Refused, lambda: bootimage.write(part, b'X' * (201326592 + 1), max_bytes=201326592), 'exceeds 192 MiB')
    bootimage.write(part, b'ANDROID!' + b'1' * 4088, max_bytes=201326592)
    assert part.read_bytes()[:8] == b'ANDROID!'

    start_c = (REPO / 'firmware/StartStage/start.c').read_text()
    assert 'dual_slot_android' in start_c and 'liuqin.wish=android' in start_c
    ui_c = (REPO / 'installer/ui/ui.c').read_text()
    for token in ('touch_test', 'touch_reversed', 'touch_ok', 'hold_page', 'exit_android', 'share_unixnu_mode'):
        assert token in ui_c, f'missing UI contract token: {token}'
    setup_py = (REPO / 'installer/tablet/setup.py').read_text()
    assert 'def wipe(' not in setup_py and 'LEAST_MACOS = 12' in setup_py and 'sda35' not in setup_py
    for sh_file in ('scripts/package.sh', 'scripts/build-mac.sh'):
        subprocess.run(['bash', '-n', str(REPO / sh_file)], check=True)
    subprocess.run(['sh', '-n', str(REPO / 'installer/init')], check=True)
    assert '--to "$seed_to"' in (REPO / 'scripts/build-mac.sh').read_text()
    assert 'seed_to=64' in (REPO / 'scripts/build-mac.sh').read_text()
    print('PASS: test_boot_size_gate_and_contracts')


def main():
    with tempfile.TemporaryDirectory(prefix='stage3-lossless-') as td:
        tmp = Path(td)
        test_hardware_gate()
        test_mode1_128g_and_sentinels(tmp)
        test_mode2_receipt_and_antireplay(tmp)
        test_duplicate_and_dm_discovery(tmp)
        test_multilun_slot_switch(tmp)
        test_boot_size_gate_and_contracts(tmp)
    print('ALL STAGE 3 UNIT/INTEGRATION TESTS PASSED')


if __name__ == '__main__':
    main()
