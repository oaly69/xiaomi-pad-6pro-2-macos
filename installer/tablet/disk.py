# SPDX-License-Identifier: BSD-2-Clause-Patent
"""The partition table of the tablet's storage: reading it, sharing userdata with lossless `unixnu` (or legacy `macos`),
and dynamic partition/device-mapper discovery without hardcoded disk/partition names.

Only two entries ever change on LUN 0: the end of `userdata` (after lossless shrink verification) and the tail
partition `unixnu` (or legacy `macos`). `userdata.first` is strictly immutable. Primary and backup GPT copies are
validated before writes, written backup-first with fsync, and read back with automatic rollback on failure."""
import fcntl
import os
import struct
import time
import uuid
import zlib
from pathlib import Path

SECTOR = 4096
GIB = 1 << 30
MIB = 1 << 20
ALIGN_1M = MIB // SECTOR
ALIGN = 4 * MIB // SECTOR
HEADER = struct.Struct('<8sIIIIQQQQ16sQIII')
ENTRY = struct.Struct('<16s16sQQQ72s')
APFS = uuid.UUID('7C3457EF-0000-11AA-AA11-00306543ECAC').bytes_le
USERDATA = uuid.UUID('1B81E7E6-F50D-419B-A739-2AEEF8DA3335').bytes_le, 1 << 60
LEAST_ANDROID = 16      # GiB floor for raw Android partition size
LEAST_UNIXNU_GIB = 32
MAX_UNIXNU_GIB = 50
DEFAULT_UNIXNU_GIB = 40
MIN_ANDROID_FREE_AFTER_GIB = 20
BLKRRPART = 0x125f
BLKFLSBUF = 0x1261
BLKGETSIZE64 = 0x80081272
# The partitions in front of userdata, in the order of the factory table. Their sizes differ between storage sizes; the names do not.
BEFORE = ('switch ssd dbg bk01 bk02 bk03 bk04 keystore frp countrycode misc bk05 logfs ffu oops devinfo metadata bk06 bk07 bk08 persist '
          'persistbak mtdblk crash_history minidump rawdump cust super vbmeta_system_a vbmeta_system_b bk010 mem mbnconfig rescue').split()

# The A/B bits of a partition's GPT attributes: bit 50 active, 51-53 tries left, 54 started successfully, 55 unbootable.
ACTIVE, SUCCESSFUL, UNBOOTABLE = 1 << 50, 1 << 54, 1 << 55
TRIES_MASK = 0x7 << 51
TRIES_DEFAULT = 7 << 51


class Refused(Exception):
    """Something is not as this program knows it. Nothing was written because of it."""


def need(condition, message):
    if not condition:
        raise Refused(message)


class Partition:
    def __init__(self, index, data):
        self.index, self.data = index, bytes(data)
        self.kind, self.guid, self.first, self.last, self.flags, name = ENTRY.unpack(self.data)
        self.name = name.decode('utf-16-le', 'replace').split('\0')[0]

    @property
    def number(self):
        return self.index + 1

    @property
    def bytes(self):
        return (self.last - self.first + 1) * SECTOR


def header_crc(header, size):
    return zlib.crc32(header[:16] + bytes(4) + header[20:size]) & 0xffffffff


def block_size_bytes(path):
    """Return block device or regular file size in bytes (equivalent to `blockdev --getsize64`)."""
    p = str(path)
    fd = os.open(p, os.O_RDONLY)
    try:
        try:
            buf = bytearray(8)
            fcntl.ioctl(fd, BLKGETSIZE64, buf)
            val = struct.unpack('<Q', buf)[0]
            if val > 0:
                return val
        except OSError:
            pass
        return os.lseek(fd, 0, os.SEEK_END)
    finally:
        os.close(fd)


class Table:
    """Both copies of a GPT (4096-byte sectors), read and checked."""

    def __init__(self, path):
        self.path = str(path)
        with open(self.path, 'rb') as disk:
            self.header, self.entries = self._copy(disk, 1)
            self.backup, entries = self._copy(disk, self.fields[6])
        need(entries == self.entries, 'the two copies of the partition table differ')
        self.count, self.first_usable, self.last_usable = self.fields[11], self.fields[7], self.fields[8]
        self.parts = [Partition(i, self.entries[128 * i:128 * i + 128]) for i in range(self.count) if any(self.entries[128 * i:128 * i + 16])]
        self.parts.sort(key=lambda p: p.first)
        end = self.first_usable - 1
        for part in self.parts:
            need(end < part.first <= part.last <= self.last_usable, f'partition {part.name} overlaps another one')
            end = part.last

    @property
    def fields(self):
        return HEADER.unpack_from(self.header)

    @staticmethod
    def _copy(disk, lba):
        disk.seek(lba * SECTOR)
        header = disk.read(SECTOR)
        need(len(header) == SECTOR, 'the storage has no partition table with 4096-byte sectors')
        f = HEADER.unpack_from(header)
        need(f[0] == b'EFI PART' and 92 <= f[2] <= SECTOR and f[3] == header_crc(header, f[2]) and f[5] == lba and f[12] == 128 and 1 <= f[11] <= 128,
             f'the partition table at sector {lba} is damaged')
        disk.seek(f[10] * SECTOR)
        entries = disk.read(-(-f[11] * 128 // SECTOR) * SECTOR)
        need((zlib.crc32(entries[:f[11] * 128]) & 0xffffffff) == f[13], f'the partition entries of sector {lba} are damaged')
        return header, entries

    def part(self, name):
        found = [p for p in self.parts if p.name == name]
        need(len(found) < 2, f'there are {len(found)} partitions named {name}')
        return found[0] if found else None

    def write(self, entries):
        """Write new entries into both copies, the backup first, and read them back. The old table is put back if that fails."""
        need(len(entries) == len(self.entries), 'wrong size of the partition entries')
        crc = zlib.crc32(entries[:self.count * 128]) & 0xffffffff

        def renewed(header):
            header = bytearray(header)
            struct.pack_into('<I', header, 88, crc)
            struct.pack_into('<I', header, 16, header_crc(bytes(header), HEADER.unpack_from(header)[2]))
            return bytes(header)

        def put(new_backup, new_primary, new_entries):
            with open(self.path, 'r+b') as disk:
                for header in (new_backup, new_primary):
                    f = HEADER.unpack_from(header)
                    disk.seek(f[10] * SECTOR)
                    disk.write(new_entries)
                    disk.flush()
                    os.fsync(disk.fileno())
                    disk.seek(f[5] * SECTOR)
                    disk.write(header)
                    disk.flush()
                    os.fsync(disk.fileno())
        try:
            put(renewed(self.backup), renewed(self.header), entries)
            again = Table(self.path)
            need(again.entries == entries, 'the partition table does not read back as it was written')
            return again
        except Exception:
            put(self.backup, self.header, self.entries)
            raise


class Storage:
    """LUN 0 GPT supporting lossless `userdata` + `unixnu` (and read/update compatibility for legacy `macos`)."""

    def __init__(self, path):
        self.path = str(path)
        self.table = Table(path)
        names = [p.name for p in self.table.parts]
        need(names[:len(BEFORE)] == BEFORE, 'the partitions are not those of a Xiaomi Pad 6 Pro')
        self.tail = names[len(BEFORE):]
        # Reject duplicate or simultaneous `unixnu` + `macos` entries explicitly.
        unixnu_parts = [p for p in self.table.parts if p.name == 'unixnu']
        legacy_parts = [p for p in self.table.parts if p.name == 'macos']
        need(len(unixnu_parts) <= 1, 'duplicate unixnu partitions detected')
        need(len(legacy_parts) <= 1, 'duplicate macos partitions detected')
        need(not (unixnu_parts and legacy_parts), 'both unixnu and legacy macos partitions exist simultaneously')
        need(
            self.tail in (['userdata'], ['userdata', 'unixnu'], ['userdata', 'macos'], ['unixnu'], ['macos']),
            'behind the system partitions there is ' + (', '.join(self.tail) or 'nothing')
            + '; only userdata, unixnu/macos, or both, are supported. '
            'If Ubuntu is installed, give its space back with its own installer first',
        )
        self.userdata = self.table.part('userdata')
        self.unixnu = unixnu_parts[0] if unixnu_parts else None
        self.legacy_macos = legacy_parts[0] if legacy_parts else None
        self.macos = self.unixnu or self.legacy_macos
        if self.unixnu:
            need(0 <= self.table.last_usable - self.unixnu.last < 4 * MIB // SECTOR,
                 'unixnu does not reach the aligned end of the storage')
        elif self.legacy_macos:
            need(self.legacy_macos.last == self.table.last_usable, 'macos does not reach the end of the storage')
        if self.userdata and not self.macos:
            need(self.userdata.last == self.table.last_usable, 'userdata does not reach the end of the storage')

    @property
    def macos_name(self):
        return self.macos.name if self.macos else 'unixnu'

    def free(self, but=()):
        index = next((i for i in range(self.table.count) if i not in {p.index for p in self.table.parts} | set(but)), None)
        need(index is not None, 'the partition table has no free entry')
        return index

    def android(self):
        """Android's userdata geometry: (index, kind, guid, first_lba, flags). Requires userdata to exist for lossless mode."""
        need(self.userdata is not None, 'no userdata partition found; single-OS destructive wipe layout is disabled')
        data = self.userdata
        return data.index, data.kind, data.guid, data.first, data.flags

    @property
    def room(self):
        """Whole GiB owned by userdata + unixnu/macos."""
        if self.userdata is not None:
            return (self.table.last_usable + 1 - self.userdata.first) * SECTOR // GIB
        return (self.table.last_usable + 1 - self.macos.first) * SECTOR // GIB

    def shared(self, android_gib, *, partition_name='unixnu', align_sectors=ALIGN_1M):
        """Build updated GPT entries splitting `userdata` without deleting Android (`android_gib >= LEAST_ANDROID`).
        WARNING: Callers MUST verify F2FS shrink boundary (Mode 1 or Mode 2 Receipt) via lossless.py before calling apply()."""
        need(partition_name in ('unixnu', 'macos'), f'unsupported partition name: {partition_name}')
        need(android_gib != 0, '0 GB Android (single-OS destructive erase) is disabled in lossless dual-boot mode')
        index, kind, guid, first, flags = self.android()
        start = -(-(first + android_gib * GIB // SECTOR) // align_sectors) * align_sectors
        need(android_gib >= LEAST_ANDROID and start + align_sectors < self.table.last_usable, 'this size for Android does not fit')
        entries = bytearray(self.table.entries)
        ENTRY.pack_into(entries, 128 * index, kind, guid, first, start - 1, flags, 'userdata'.encode('utf-16-le'))
        target_index = self.macos.index if self.macos else self.free([index])
        target_guid = self.macos.guid if self.macos else uuid.uuid4().bytes_le
        ENTRY.pack_into(entries, 128 * target_index, APFS, target_guid, start,
                        self.table.last_usable, 0, partition_name.encode('utf-16-le'))
        return bytes(entries)

    def lossless_split_entries(self, new_userdata_last_lba, unixnu_first_lba, unixnu_last_lba, *, partition_name='unixnu'):
        """Build GPT entries for an already-validated lossless split. `userdata.first` is strictly preserved."""
        need(partition_name == 'unixnu', f'lossless split must create partition named unixnu, got {partition_name!r}')
        need(self.userdata is not None, 'userdata partition is missing')
        need(self.macos is None, f'partition {self.macos.name if self.macos else ""} already exists; refusing to overwrite')
        data = self.userdata
        need(data.first < new_userdata_last_lba < unixnu_first_lba <= unixnu_last_lba <= self.table.last_usable,
             'invalid lossless split LBA bounds')
        need(new_userdata_last_lba + 1 == unixnu_first_lba, 'userdata and unixnu must be contiguous with zero overlap')
        need((unixnu_first_lba * SECTOR) % MIB == 0, 'unixnu start LBA must be 1 MiB aligned')
        entries = bytearray(self.table.entries)
        ENTRY.pack_into(entries, 128 * data.index, data.kind, data.guid, data.first, new_userdata_last_lba,
                        data.flags, 'userdata'.encode('utf-16-le'))
        target_index = self.free([data.index])
        ENTRY.pack_into(entries, 128 * target_index, APFS, uuid.uuid4().bytes_le, unixnu_first_lba,
                        unixnu_last_lba, 0, partition_name.encode('utf-16-le'))
        return bytes(entries)

    def apply(self, entries):
        self.table.write(entries)
        reread(self.path)
        self.__init__(self.path)


def reread(path):
    """Have the kernel take the new table."""
    if not str(path).startswith('/dev/'):
        return
    for _ in range(20):
        with open(path, 'rb') as disk:
            try:
                fcntl.ioctl(disk, BLKRRPART)
                return
            except OSError:
                time.sleep(0.5)
    raise OSError('the kernel did not take the new partition table; restart the tablet and start again')


def mark_successful(path, name):
    """Mark a slot partition successful without ever setting UNBOOTABLE."""
    table = Table(path)
    part = table.part(name)
    need(part is not None, f'there is no {name}')
    wanted = (part.flags | SUCCESSFUL) & ~UNBOOTABLE
    if wanted == part.flags:
        return False
    entries = bytearray(table.entries)
    struct.pack_into('<Q', entries, 128 * part.index + 48, wanted)
    table.write(bytes(entries))
    return True


def active_slot_from_gpt(part_nodes):
    """Determine active slot suffix ('_a' or '_b') by reading each boot partition's OWN disk GPT table.
    Supports both same-disk (e.g. boot_a=sde14, boot_b=sde43) and cross-disk (e.g. sde/sdf) UFS layouts."""
    active = []
    tables = {}
    for suffix in ('_a', '_b'):
        key = 'boot' + suffix
        need(key in part_nodes, f'missing partition node for {key}')
        disk_path = part_nodes[key][1]
        if disk_path not in tables:
            tables[disk_path] = Table(disk_path)
        part = tables[disk_path].part(key)
        need(part is not None, f'{key} not found in GPT of {disk_path}')
        if part.flags & ACTIVE:
            active.append(suffix)
    need(len(active) == 1, f'cannot unambiguously determine active slot from GPT (found active={active})')
    return active[0]


def detect_slots(part_nodes, words=None):
    """Return (active_suffix, inactive_suffix) dynamically from bootargs/cmdline or multi-LUN GPT."""
    suffix = (words or {}).get('androidboot.slot_suffix', '')
    if suffix not in ('_a', '_b'):
        suffix = active_slot_from_gpt(part_nodes)
    other = '_b' if suffix == '_a' else '_a'
    return suffix, other


def find_dm_for_partition(raw_part_path, *, sysfs='/sys/class/block', mounts='/proc/mounts'):
    """Locate the decrypted /dev/block/dm-* device backed by RAW_PART_PATH via sysfs slaves (no dmsetup needed)."""
    raw_name = Path(raw_part_path).resolve().name
    for dm_dir in sorted(Path(sysfs).glob('dm-*')):
        slaves_dir = dm_dir / 'slaves'
        if not slaves_dir.is_dir():
            continue
        slaves = [p.name for p in slaves_dir.iterdir() if not p.name.startswith('.')]
        if slaves == [raw_name]:
            dm_path = f'/dev/block/{dm_dir.name}'
            if not Path(dm_path).exists():
                dm_path = f'/dev/{dm_dir.name}'
            return dm_path
    # Fallback: inspect /proc/mounts for /data -> dm-* matching raw slave
    try:
        for line in Path(mounts).read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == '/data' and 'dm-' in parts[0]:
                dm_name = Path(parts[0]).resolve().name
                slaves_dir = Path(sysfs) / dm_name / 'slaves'
                if slaves_dir.is_dir():
                    slaves = [p.name for p in slaves_dir.iterdir() if not p.name.startswith('.')]
                    if slaves == [raw_name]:
                        return str(Path(parts[0]).resolve())
    except OSError:
        pass
    return None


def nodes(sysfs='/sys/class/block', by_name='/dev/block/by-name'):
    """{partition name: (partition node, parent disk node)} discovered dynamically from /dev/block/by-name and sysfs."""
    found = {}
    by_name_dir = Path(by_name)
    if by_name_dir.is_dir():
        for link in sorted(by_name_dir.iterdir()):
            try:
                target = link.resolve(strict=True)
                sys_entry = Path(sysfs) / target.name
                parent_name = sys_entry.resolve(strict=True).parent.name
                found[link.name] = (str(target), f'/dev/{parent_name}')
            except OSError:
                continue
    sys_root = Path(sysfs)
    if sys_root.is_dir():
        for entry in sorted(sys_root.iterdir()):
            try:
                facts = dict(line.split('=', 1) for line in (entry / 'uevent').read_text().splitlines() if '=' in line)
            except OSError:
                continue
            partname = facts.get('PARTNAME')
            devname = facts.get('DEVNAME')
            if partname and devname and partname not in found:
                parent_name = entry.resolve().parent.name
                found[partname] = (f'/dev/{devname}', f'/dev/{parent_name}')
    return found
