#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Lossless dual-system installer on Xiaomi Pad 6 Pro (`liuqin`, 8 GB / 128 GB, Tianma `touch-fw=1`).

  setup.py [--pack FOLDER] [--ui COMMAND]

Key safety guarantees:
  - Default flow is lossless dual-boot only (`userdata` is shrunk via `lossless.py` Mode 1 or Mode 2 Receipt,
    never wiped; `metadata` is never wiped; `0 GB` single-OS destructive erase is removed).
  - Mandatory first-screen 2-point touch direction self-test (left-top then right-top); X-axis mirror locks all
    write actions immediately.
  - Hard hardware gate blocking 12 GB mismatch and CSOT (`m81_42_02_0b`) panels on Tianma-locked builds.
  - Hard battery gate (< 50% and not charging blocks shrink/write).
  - 2-second hold-to-confirm after read-only `inspect + plan` sector summary.
  - Dual-slot isolation: only writes `unixnu` and the installer's own `boot_${SLOT_MACOS}`; never touches
    `SLOT_ANDROID`. Combined boot image is checked against `blockdev --getsize64` (`<= 201,326,592` B).
  - Permanent top-bar button "退出并切回原安卓" runs `slot_switch.py` boot-chain validation and safe rollback."""
import argparse
import ctypes
import hashlib
import http.client
import json
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / 'scripts')]
import apple  # noqa: E402
import bootimage  # noqa: E402
import disk  # noqa: E402
import liuqin_variant  # noqa: E402
import lossless  # noqa: E402
import model  # noqa: E402
import net  # noqa: E402
import payload  # noqa: E402
import seed  # noqa: E402
import seedcfg  # noqa: E402
import slot_switch  # noqa: E402
import start_image  # noqa: E402
import system  # noqa: E402
from disk import GIB, Refused, need  # noqa: E402

RELEASE = 'https://api.github.com/repos/oaly69/xiaomi-pad-6pro-2-macos/releases/latest'
LATEST = 'https://github.com/oaly69/xiaomi-pad-6pro-2-macos/releases/latest/download/'
LEAST_MACOS = 12          # Matches make-installer-seed.py --from 12 so 32-50 GiB unixnu partitions are supported
INITRD = Path('/sys/firmware/initrd')
KEEP_ON = '请接上充电器，不要关机或按电源键。缩容与写入期间已锁定防息屏；断网支持断点续传。'


class Back(Exception):
    pass


class ExitAndroid(Exception):
    pass


def set_screen_awake():
    blank = Path('/sys/class/graphics/fb0/blank')
    if blank.exists():
        try:
            blank.write_text('0\n')
        except OSError:
            pass


class Ui:
    def __init__(self, command):
        self.program = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.status, self.page = '', ''

    def show(self, page, **fields):
        self.page = page
        self.program.stdin.write(json.dumps(dict(fields, page=page, status=self.status), ensure_ascii=False) + '\n')
        self.program.stdin.flush()

    def ask(self, page, **fields):
        self.show(page, **fields)
        answer = {'id': 'stop'}
        while answer.get('id') == 'stop':
            line = self.program.stdout.readline()
            if not line:
                raise SystemExit('the interface is gone')
            answer = json.loads(line)
        if answer.get('id') == 'back':
            raise Back
        if answer.get('id') == 'exit_android':
            raise ExitAndroid
        return answer

    def choose(self, title, text, items, **fields):
        return self.ask('list', title=title, text=text, items=items, **fields)['id']


class Work:
    """Progress page with live scrolling log, screen-awake enforcement, and power-key lock."""

    def __init__(self, ui, title, steps, shares, load, stop, note=KEEP_ON, *, lock_power=True, lock_exit=False):
        self.ui, self.title, self.steps, self.shares, self.load, self.stop, self.note = ui, title, steps, shares, load, stop, note
        self.lock_power, self.lock_exit = lock_power, lock_exit
        self.at, self.last, self.began = -1, 0, None
        self.logs = []

    def log(self, message):
        stamp = time.strftime('%H:%M:%S')
        self.logs.append(f'[{stamp}] {message}')
        self.logs = self.logs[-80:]
        set_screen_awake()
        self.report(0, 1, force=True)

    def next(self):
        self.at += 1
        self.began = None
        set_screen_awake()
        self.report(0, 1, force=True)
        if self.at == self.load:
            threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        def here():
            return self.at == self.load and self.ui.page == 'work'
        answers = self.ui.program.stdout
        while here():
            if select.select([answers], [], [], 0.5)[0] and here():
                msg = json.loads(answers.readline() or '{}')
                if msg.get('id') == 'stop':
                    self.stop()
                    return
                if msg.get('id') == 'exit_android' and not self.lock_exit:
                    raise ExitAndroid

    def report(self, done, total, force=False, unit=None):
        now = time.monotonic()
        if not force and now - self.last < 0.5 and done < total:
            return
        self.last = now
        text = ''
        if unit == 'bytes':
            if self.began is None:
                self.began = (now, done)
            passed, more = now - self.began[0], done - self.began[1]
            text = f'{done / 1e9:.1f} / {total / 1e9:.1f} GB'
            if passed > 20 and more > 0:
                left = (total - done) * passed / more
                text += f'  ·  {more / passed / 1e6:.1f} MB/s  ·  还要约 ' + (f'{left / 60:.0f} 分钟' if left >= 90 else '1 分钟')
        percent = sum(self.shares[:max(self.at, 0)])
        if 0 <= self.at < len(self.shares):
            percent += self.shares[self.at] * done / max(total, 1)
        self.ui.show(
            'work',
            title=self.title,
            steps=self.steps,
            step=max(self.at, 0),
            percent=int(100 * percent / max(sum(self.shares), 1)),
            text=text,
            note=self.note,
            log=self.logs[-14:],
            stop=self.at == self.load,
            lock_power=self.lock_power,
            lock_exit=self.lock_exit,
        )


def words(text):
    """Android's settings in what the bootloader said."""
    found = {}
    for key, value in re.findall(r'(androidboot\.[\w.]+)\s*=\s*"?([^\s"]*)', text):
        found.setdefault(key, value)
    return found


def wished():
    if 'INSTALLER_WISH' in os.environ:
        return os.environ['INSTALLER_WISH']
    cmdline = Path('/proc/cmdline').read_text().split()
    if 'liuqin.wish=android' in cmdline:
        return 'android'
    if 'liuqin.wish=update' in cmdline:
        return 'update'
    return ''


def number_of(version):
    return tuple(int(part) for part in version.split('.'))


class Tablet:
    def __init__(self):
        said = model.said()
        self.words, self.nodes = words(said), {}
        self.changed = set()      # 'storage', 'boot'
        for _ in range(60):
            self.nodes = disk.nodes()
            if {'metadata', 'boot_a', 'boot_b'} <= self.nodes.keys() and any(k in self.nodes for k in ('userdata', 'unixnu', 'macos')):
                break
            time.sleep(0.5)
        need({'metadata', 'boot_a', 'boot_b'} <= self.nodes.keys() and any(k in self.nodes for k in ('userdata', 'unixnu', 'macos')),
             'the storage was not found')
        owner_key = 'userdata' if 'userdata' in self.nodes else ('unixnu' if 'unixnu' in self.nodes else 'macos')
        self.disk = self.nodes[owner_key][1]
        self.storage = disk.Storage(self.disk)
        # Dynamically determine active slot (where installer runs = SLOT_MACOS) and opposite untouched SLOT_ANDROID
        # using each boot partition's own parent disk GPT (multi-LUN safe).
        self.slot_suffix, self.android_suffix = disk.detect_slots(self.nodes, self.words)
        self.slot = 'boot' + self.slot_suffix
        self.android_slot = 'boot' + self.android_suffix
        with open(self.nodes[self.slot][0], 'rb') as boot:
            self.present = bootimage.Present(boot.read())
        memory = int(re.search(r'MemTotal:\s+(\d+)', Path('/proc/meminfo').read_text())[1]) << 10
        self.model = model.Model(memory, self.storage.table.last_usable * disk.SECTOR, said)
        if not self.model.panel and self.present.macos:
            try:
                self.model.touch = self.present.touch()
            except (Refused, subprocess.SubprocessError, OSError) as error:
                print('no touch firmware in the boot partition:', error, flush=True)
        kind = re.findall(r'(?:hwid\.\w+|androidboot\.(?:hwversion|hwlevel|hardware\.sku))\s*=\s*"?[^\s"]*', said)
        print(f'tablet: {self.model}; slot={self.slot} (android={self.android_slot}); memory={memory}; last_sector={self.storage.table.last_usable};', *kind, flush=True)

    def open_storage(self):
        self.nodes = disk.nodes()
        self.storage = disk.Storage(self.disk)

    @property
    def userdata_device(self):
        need('userdata' in self.nodes, 'userdata partition node not found')
        return self.nodes['userdata'][0]

    @property
    def macos_device(self):
        for _ in range(40):
            self.nodes = disk.nodes()
            for key in ('unixnu', 'macos'):
                if key in self.nodes:
                    return self.nodes[key][0]
            time.sleep(0.25)
        raise Refused('the partition for macOS (unixnu/macos) did not appear')

    def battery(self):
        """(percent, charging), or None where nothing tells."""
        level, power = None, False

        def read(path):
            with open(path, 'rb', buffering=0) as file:
                return (file.read(64) or b'').decode().strip()
        for supply in Path('/sys/class/power_supply').glob('*'):
            try:
                if read(supply / 'type') == 'Battery':
                    level = int(read(supply / 'capacity'))
                    power |= read(supply / 'status') in ('Charging', 'Full')
                elif read(supply / 'online') == '1':
                    power = True
            except (OSError, ValueError):
                continue
        return None if level is None else (level, power)

    def mounted_macos(self):
        if not self.storage.macos:
            return False
        with open(self.macos_device, 'rb') as part:
            return part.read(8) == b'SHNGROOT'

    def estimate_userdata_used_bytes(self):
        """Estimate Android used bytes safely without modifying userdata (falls back conservatively if encrypted)."""
        if self.storage.userdata is None:
            return 0
        raw_node = self.userdata_device
        mode = lossless.detect_userdata_mode(raw_node)
        if mode == 'mode2_encrypted':
            rec_path = lossless.RECEIPT_PATH
            if rec_path.is_file():
                try:
                    rec = json.loads(rec_path.read_text(encoding='utf-8'))
                    new_total = (int(rec['new_last_lba']) - int(rec['userdata_first_lba']) + 1) * disk.SECTOR
                    return max(0, new_total - int(rec['android_free_after_bytes']))
                except (OSError, ValueError, KeyError):
                    pass
            # Conservative fallback when encrypted and no receipt exists yet: keep display honest.
            return 30 * GIB
        try:
            blocks = lossless.read_f2fs_super_blocks(raw_node)
            return min(blocks * 4096, self.storage.userdata.bytes)
        except Refused:
            return self.storage.userdata.bytes


def writable(device, on):
    if str(device).startswith('/dev/') and shutil.which('blockdev'):
        subprocess.run(['blockdev', '--setrw' if on else '--setro', device], check=False)


def restart(how=''):
    os.sync()
    number = {'off': 0x4321fedc, 'bootloader': 0xa1b2c3d4}.get(how, 0x01234567)
    ctypes.CDLL(None).syscall(142, 0xfee1dead, 672274793, ctypes.c_uint(number), how.encode() if how == 'bootloader' else None)
    raise SystemExit('the tablet did not restart')


def unpack(stream, root):
    while len(head := stream.read(110)) == 110:
        need(head[:6] == b'070701', 'the new installer is damaged')
        mode, size, name_size = (int(head[6 + 8 * i:14 + 8 * i], 16) for i in (1, 6, 11))
        name = stream.read(name_size + -(110 + name_size) % 4)[:name_size - 1].decode()
        data = stream.read(size + -size % 4)[:size]
        if name in ('TRAILER!!!', '.'):
            continue
        path = root / name
        need(root in path.parents and '..' not in path.parts, 'the new installer is damaged')
        if mode >> 12 == 4:
            path.mkdir(exist_ok=True)
        elif mode >> 12 == 10:
            path.symlink_to(data.decode())
        elif mode >> 12 == 8:
            path.write_bytes(data)
            path.chmod(mode & 0o7777)


class Installer:
    def __init__(self, ui, tablet, pack):
        self.ui, self.tablet, self.pack, self.wifi = ui, tablet, pack, None
        self.online = False
        self.touch_verified = False
        self.touch_locked = False
        self.files, self.places = {}, {}

    def status(self):
        parts = [f'槽位 {self.tablet.slot_suffix}（原安卓 {self.tablet.android_suffix} 保护中）']
        battery = self.tablet.battery()
        if battery:
            parts.append(f'电量 {battery[0]}%' + ('，充电中' if battery[1] else ''))
        if self.online:
            parts.append('已联网')
        self.ui.status = '  ·  '.join(parts)

    def exit_to_android(self):
        """Safely verify Android slot boot chain, update GPT A/B bits + bBootLunEn, and reboot."""
        self.status()
        target = self.tablet.android_suffix
        try:
            self.ui.show('list', title='正在校验原安卓槽位…', text=f'正在校验槽位 {target} 引导链完整性并准备安全切回。', items=[], lock_exit=True)
            slot_switch.switch_to_slot(target, self.tablet.nodes, preserve_android_suffix=target)
        except (Refused, OSError) as error:
            self.message(
                '无法自动切回原安卓',
                f'引导链校验或切槽失败，已中止切换（原安卓槽位未被标为不可启动）：\n{error}\n\n请重启或使用 Fastboot 恢复。',
                button='知道了',
            )
            return
        self.message('已切回原安卓槽位', f'启动目标已设为 {target}（原 MIUI 14 数据完整保留）。点击确定立即重启。', button='重启进原安卓')
        restart()

    def touch_self_test(self):
        """Mandatory first-screen 2-point touch direction self-test (left-top then right-top)."""
        if self.touch_verified:
            return
        self.status()
        # Hard-block CSOT or mismatched panel BEFORE even allowing write actions.
        if self.tablet.model.panel == 'm81_42_02_0b':
            self.touch_locked = True
            self.ui.choose(
                '面板防误刷硬拦截',
                '检测到华星屏（m81_42_02_0b），本构建默认锁定天马屏（touch-fw=1），继续操作会导致触控左右完全颠倒！\n已锁定所有缩容与写入按钮。',
                [dict(id='exit_android', kind='main', title='退出并切回原安卓槽位')],
            )
            return
        while not self.touch_verified:
            ans = self.ui.ask(
                'touch_test',
                title='触控方向自检（必做）',
                text='请依次点击【左上靶点】和【右上靶点】，确认天马屏触控固件（touch-fw=1）方向未左右颠倒。',
                left_label='左上靶点',
                right_label='右上靶点',
            )
            if ans.get('id') == 'touch_ok':
                self.touch_verified = True
                self.touch_locked = False
                return
            self.touch_locked = True
            pick = self.ui.choose(
                '检测到触控方向颠倒',
                '点按位置与屏幕左右镜像相反！说明当前触控固件与面板不匹配，已硬锁定全部缩容与写入操作，防止误点破坏数据。',
                [
                    dict(id='exit_android', kind='main', title='安全退出并切回原安卓槽位'),
                    dict(id='retry', title='重新执行自检'),
                ],
            )
            if pick == 'retry':
                continue
            return

    def home(self):
        self.touch_self_test()
        tablet, pack = self.tablet, self.pack
        self.status()
        present, storage = tablet.present, tablet.storage
        installed = present.macos is not None and tablet.mounted_macos()
        items = []
        lacks = pack and tablet.model.lacks(pack.models)
        if self.touch_locked:
            text = '触控自检未通过或面板不匹配，已锁定所有写盘与缩容操作。平板上未做任何改动。'
        elif lacks:
            text = f'这台平板是 {tablet.model}。\n这个安装程序{lacks}，所以不能安装或更新 macOS。平板上什么都没有改。'
        elif pack:
            unfinished = self.unfinished()
            if installed:
                version = present.about.get('version')
                same = version == pack.version
                items.append(dict(
                    id='update',
                    kind='main',
                    title='更新 macOS' if not same else '重新写入启动部分',
                    text=f'{"从 " + version + " " if version else ""}更新到 {pack.version}。保留你的 macOS 文件和原安卓数据。'
                    if not same else f'已经是 {pack.version}。仅重写当前槽位 {tablet.slot} 启动镜像。',
                ))
            if unfinished is not None:
                items.append(dict(id='continue', kind='main', title='继续安装', text=f'上次装到一半，系统已经下载 {unfinished:.0%}，从那里接着来。'))
            if storage.macos is None:
                items.append(dict(
                    id='install',
                    kind='plain' if items else 'main',
                    title='无损安装 macOS 双系统',
                    text='仅开放「无损保留原安卓」模式：先预演扇区变更，按住 2 秒确认后划分 unixnu 分区（默认 40 GiB）。',
                ))
            elif not installed:
                items.append(dict(
                    id='continue',
                    kind='main',
                    title='在已有 unixnu/macos 分区安装 macOS',
                    text=f'检测到独立分区 {storage.macos_name}（{storage.macos.bytes / GIB:.1f} GiB），不改动原安卓分区。',
                ))
        else:
            items.append(dict(id='online', kind='main', title='检查更新', text='联网检查新版本安装器。保留原安卓与 macOS 数据。'))

        items.append(dict(id='power', title='重新启动或关机', text='什么都不改。'))
        text = text if (lacks or self.touch_locked) else (
            'macOS 和原安卓都在这台平板上（双槽隔离模式）。' if installed else
            '默认仅开放「无损保留原安卓双系统」模式：绝不清空原安卓 userdata 或 metadata。'
        )
        note = f'安装程序 {pack.version if pack else present.about.get("version", "")}  ·  {tablet.model}' + (
            '（社区适配）' if tablet.model.community and not lacks else ''
        )
        choice = self.ui.choose('无法继续' if (lacks or self.touch_locked) else '你想做什么？', text, items, note=note)
        {'update': self.update, 'continue': self.go_on, 'install': self.install, 'online': self.newer, 'power': self.power}[choice]()

    def asked(self):
        if not self.pack:
            self.newer()
        elif self.tablet.model.lacks(self.pack.models):
            return
        elif self.tablet.present.macos is not None and self.tablet.mounted_macos():
            target = system.System(self.tablet.macos_device, self.pack.system)
            try:
                same = target.is_there()
            finally:
                target.close()
            if same:
                self.update()

    def power(self):
        how = self.ui.choose('重新启动或关机', '', [
            dict(id='', kind='main', title='重新启动'),
            dict(id='off', title='关机'),
            dict(id='bootloader', title='进入 Fastboot', text='救砖备胎或电脑调试用。'),
        ], back=True)
        restart(how)

    def message(self, title, text, button='知道了', **fields):
        self.ui.choose(title, text, [dict(id='ok', kind='main', title=button)], **fields)

    def region(self):
        items = [dict(id=code, title=info['title'], text=info['zone']) for code, info in seedcfg.REGIONS.items()]
        return self.ui.choose('语言和地区', '选择语言、地区和时区。装好以后也可以在系统设置里改。', items, small=True, back=True)

    def account(self):
        choice = self.ui.choose(
            'macOS 管理员',
            '安装时会创建管理员账户并启用自动登录。默认账户是 admin / admin，进入桌面后请立即修改密码；也可以现在自定义。',
            [
                dict(id='default', kind='main', title='使用默认账户', text='admin / admin（登录后请立即改密）'),
                dict(id='custom', kind='main', title='自己设置用户名和密码', text='创建管理员账户并启用自动登录'),
            ],
            back=True,
        )
        if choice == 'default':
            return seedcfg.DEFAULT_USER, seedcfg.DEFAULT_PASSWORD
        error, user = '', ''
        while True:
            user = self.ui.ask('type', title='用户名', text=error or '以小写字母开头，只能包含小写字母、数字和下划线，最长 31 个字符。',
                               button='下一步', least=1, value=user, back=True)['text']
            fault = seedcfg.account_fault(user, 'x')
            if fault == 'user':
                error = '用户名要以小写字母开头，只能包含小写字母、数字和下划线，最长 31 个字符。'
            elif fault == 'reserved':
                error = '这是系统账户名，请换一个。'
            else:
                break
        error = ''
        while True:
            password = self.ui.ask('type', title='密码', text=error or '自动登录会以容易还原的形式存在平板上，不要用重要密码。',
                                   button='下一步', least=1, value='', mask=True, back=True)['text']
            confirm = self.ui.ask('type', title='确认密码', text='再输入一遍密码。', button='下一步', least=1, value='', mask=True, back=True)['text']
            if password != confirm:
                error = '两次输入的密码不一样，请重新输入。'
                continue
            if seedcfg.account_fault(user, password):
                error = '密码不能为空。'
                continue
            return user, password

    def settings(self):
        region = self.region()
        user, password = self.account()
        return dict(user=user, password=password, region=region)

    def network(self, always=False):
        if self.online and not always:
            return
        self.ui.show('list', title='正在查找网络…', text='', items=[])
        try:
            if net.cable():
                self.online = True
                self.status()
                return
        except (net.Failed, OSError, subprocess.SubprocessError):
            pass
        why = {
            'radio': '无线网卡 qca6490 没有准备好。重新启动平板再试一次。',
            'scan': '搜索没有成功，再试一次。',
            'password': '密码不对，或者路由器拒绝了连接。',
            'timeout': '连不上这个网络。离路由器近一点再试。',
            'address': '连上了，但是路由器没有分配地址。',
            'internet': '连上了，但是这个网络不能上网。换一个网络。',
            'page': '这个网络要先在网页上登录，请换用手机热点。',
            'proxy': '连不上填的 HTTP 代理，检查一下地址和端口。',
        }
        error = ''
        while True:
            try:
                self.wifi = self.wifi or net.Wifi()
                if self.wifi.connected():
                    try:
                        net.reach()
                        self.online = True
                        self.status()
                        return
                    except net.Failed as problem:
                        self.wifi.leave()
                        error = why[problem.why]
                self.ui.show('list', title='正在搜索 Wi-Fi…', text=error, items=[])
                found = self.wifi.scan()
            except (net.Failed, OSError, subprocess.SubprocessError) as problem:
                print('Wi-Fi:', getattr(problem, 'why', type(problem).__name__), flush=True)
                self.wifi = None
                self.ui.choose('没有找到 Wi-Fi', why.get(getattr(problem, 'why', ''), why['radio']), [dict(id='again', kind='main', title='再试一次')], back=True)
                continue
            items = [dict(id=str(number), title=one['name'], bars=one['bars'], text='需要密码' if one['secure'] else '') for number, one in enumerate(found)]
            choice = self.ui.choose('连接 Wi-Fi', error or ('点一个网络。' if items else '附近没有搜到网络。'),
                                    [*items, dict(id='again', title='重新搜索'), dict(id='proxy', title='HTTP 代理（可选）', text=net.proxy())], small=True, back=True)
            error = ''
            if choice == 'again':
                continue
            if choice == 'proxy':
                self.proxy()
                continue
            one = found[int(choice)]
            try:
                password = self.ui.ask('type', title=one['name'], text='输入这个网络的密码。', button='连接', least=8, back=True)['text'] if one['secure'] else ''
            except Back:
                continue
            self.ui.show('list', title='正在连接…', text=one['name'], items=[])
            try:
                self.wifi.connect(one['name'], password)
                self.online = True
                self.status()
                return
            except (net.Failed, OSError) as problem:
                print('Wi-Fi:', getattr(problem, 'why', type(problem).__name__), flush=True)
                error = why.get(getattr(problem, 'why', ''), why['timeout'])

    def proxy(self):
        text = '填 主机:端口，比如 192.168.1.10:7890。留空就是不用代理。'
        try:
            while not net.use_proxy(self.ui.ask('type', title='HTTP 代理', text=text, button='确定', value=net.proxy(), back=True)['text']):
                text = '写法不对，要写成 主机:端口，比如 192.168.1.10:7890。'
        except Back:
            pass

    def stop(self):
        print('stopped by the user', flush=True)
        if self.wifi:
            self.wifi.leave()
        self.ui.program.kill()
        os.execv(sys.executable, sys.orig_argv)

    def fitting(self):
        need(not self.touch_locked, '触控方向自检未通过，禁止继续')
        kind = self.tablet.model
        lacks = kind.lacks(self.pack.models)
        need(not lacks, f'{kind}：{lacks}')
        lock_tianma = (self.pack.models.get('touch') == [1])
        try:
            liuqin_variant.validate_hardware_gate(
                device='liuqin',
                detected_ram_gb=kind.memory,
                detected_panel=kind.panel,
                target_ram_gb=kind.memory,
                target_touch_fw=kind.touch,
                lock_tianma=lock_tianma,
            )
        except liuqin_variant.HardwareGateError as exc:
            raise Refused(str(exc)) from exc
        self.pack.choose(kind.memory)

    def ready(self):
        tablet = self.tablet
        apple.ready()
        payload.ready()
        if self.pack:
            self.pack.ready()
        need(shutil.which('zstd'), 'zstd is missing')
        battery = tablet.battery()
        while battery is not None and battery[0] < lossless.MIN_BATTERY_PERCENT and not battery[1]:
            self.ui.choose(
                '电量不足（硬拦截）',
                f'当前电量仅 {battery[0]}%（低于 {lossless.MIN_BATTERY_PERCENT}% 且未充电）。\n为避免缩容或写入中途断电，请接上充电器后再继续。',
                [dict(id='ok', kind='main', title='已插电，重新检测'), dict(id='exit_android', title='退出并切回原安卓')],
                back=True,
            )
            battery = tablet.battery()

    def number(self):
        if self.tablet.present.macos:
            try:
                return self.tablet.present.volume()[1]
            except (Refused, subprocess.SubprocessError, OSError) as error:
                print('no device number in the boot partition:', error, flush=True)
        return bootimage.new_number(self.tablet.words.get('androidboot.serialno'))

    def unfinished(self):
        if not self.tablet.storage.macos or self.tablet.mounted_macos():
            return None
        try:
            disk_ = system.System(self.tablet.macos_device, self.pack.system)
        except Refused:
            return None
        try:
            state, windows = disk_._state(), self.pack.system['windows']
            done = sum(w['source']['size'] for w in windows if w['name'] in state.get('windows', [])) + (state.get('window') or {}).get('at', 0)
            return done / sum(w['source']['size'] for w in windows) if state else None
        finally:
            disk_.close()

    def fetch(self, start, size, report=lambda count: None):
        stream = apple.Remote(self.pack.system['url'], start, size, progress=report)
        try:
            return stream.read(size)
        finally:
            stream.close()

    # ---- lossless dual-system install flow

    def install(self):
        tablet, storage = self.tablet, self.tablet.storage
        self.fitting()
        self.ready()
        need(storage.userdata is not None, '找不到原安卓 userdata 分区，无损双系统模式已中止')

        # Phase 1: Read-only inspect
        used_bytes = tablet.estimate_userdata_used_bytes()
        inspection = lossless.inspect(tablet.disk, tablet.userdata_device, used_bytes)
        if inspection.mode == 'mode2_encrypted' and not inspection.receipt_valid:
            self.ui.choose(
                '需要原安卓预缩容凭证（模式 2 硬拦截）',
                '检测到原厂 userdata 已启用硬件元数据加密（wrappedkey_v0），离线安装器无法直接挂载缩容。\n\n'
                f'原因：{inspection.receipt_error}\n\n平板 GPT 分区表未做任何改动。请安全退出并回到原安卓 KernelSU 模块完成在线预缩容。',
                [dict(id='exit_android', kind='main', title='安全退出并切回原安卓')],
            )
            return

        image_bytes = self.pack.system['image_bytes']
        sys_reserve_gib = -(-(image_bytes + system.GUARD * system.BLOCK + system.RESERVE) // GIB)
        room = storage.room
        least_unixnu = max(lossless.MIN_UNIXNU_GIB, sys_reserve_gib + LEAST_MACOS)
        most_unixnu = min(lossless.MAX_UNIXNU_GIB, room - disk.LEAST_ANDROID)
        default_unixnu = min(max(lossless.DEFAULT_UNIXNU_GIB, least_unixnu), most_unixnu)
        used_gib = int(-(-used_bytes // GIB))

        answer = self.ui.ask(
            'share',
            mode='unixnu',
            title='无损分配 macOS 空间',
            text='仅开放「无损保留原安卓双系统」模式。拖动滑块调整 unixnu 分区大小（默认 40 GiB）。',
            button='预演分区变更',
            total=room,
            least=least_unixnu,
            most=most_unixnu,
            value=default_unixnu,
            sys_reserve_gib=sys_reserve_gib,
            android_used_gib=used_gib,
            min_android_free_gib=lossless.MIN_ANDROID_FREE_AFTER_GIB,
            back=True,
            note='macOS 总分区 = 只读系统卷与预留（约 18–19 GiB）+ 用户可写 APFS Data 卷（40 GiB 分区约得 20 GiB 可写空间）。',
        )
        target_unixnu_gib = int(answer['value'])

        # Phase 1b: Read-only plan dry-run summary
        shrink_plan = lossless.plan(inspection, target_unixnu_gib, image_bytes=image_bytes)
        settings = self.settings()
        self.network()
        self.rehearse(settings, (shrink_plan.unixnu_last_lba - shrink_plan.unixnu_first_lba + 1) * disk.SECTOR)

        battery = tablet.battery()
        low_battery = (battery is not None and battery[0] < lossless.MIN_BATTERY_PERCENT and not battery[1])
        summary_text = '\n'.join(shrink_plan.summary_lines()) + f'\n账户: {settings["user"]}（默认请登录后尽快改密）'
        if low_battery:
            summary_text += f'\n\n警告：电量 {battery[0]}% 且未充电，已硬拦截确认按钮。'

        confirm = self.ui.ask(
            'hold',
            title='核对扇区变更并按住 2 秒确认',
            text=summary_text,
            button='按住 2 秒开始无损缩容并安装',
            hold_ms=lossless.HOLD_CONFIRM_MS,
            disabled=low_battery,
            back=True,
        )
        held_ms = int(confirm.get('held_ms', 0))
        self.do_install(shrink_plan, settings, held_ms=held_ms)

    def go_on(self):
        self.fitting()
        self.ready()
        own = self.own_data()
        if own:
            self.network()
            self.do_update()
        else:
            settings = self.settings()
            self.network()
            self.rehearse(settings, self.tablet.storage.macos.bytes)
            self.do_install(None, settings, held_ms=lossless.HOLD_CONFIRM_MS)

    def rehearse(self, settings, most):
        self.ui.show('list', title='正在准备账户…', text='', items=[])
        blob, _, identity = seed.for_size(self.pack.seeds, system.largest_seed(most, self.pack.system['image_bytes']))
        seedcfg.apply(blob, identity, settings)

    def own_data(self):
        if not self.tablet.present.macos or not self.tablet.storage.macos:
            return None
        try:
            blob, number = self.tablet.present.volume()
            target = system.System(self.tablet.macos_device, self.pack.system)
        except (Refused, subprocess.SubprocessError) as error:
            print('no data to keep:', error, flush=True)
            return None
        try:
            size, pages = seed.pages_of(blob)
            return (blob, number) if target.has_store(size, seed.identity(size, pages)) else None
        finally:
            target.close()

    def put_system(self, target, work):
        there = target.is_there()
        if not there:
            target.write()
        work.next()
        try:
            target.check()
        except Refused as error:
            if not there:
                raise
            print('the system on the partition is damaged:', error, flush=True)
            work.at -= 2
            work.next()
            target.write()
            work.next()
            target.check()

    def do_install(self, shrink_plan, settings=None, *, held_ms=0):
        """Lossless install: NEVER wipes `userdata` or `metadata`; NEVER writes `SLOT_ANDROID`."""
        tablet, pack = self.tablet, self.pack
        settings = seedcfg.settings(**(settings or {}))
        steps = ['无损缩容并建立 unixnu 分区', '从苹果下载并写入系统（断点续传）', '核对写入的内容', '制作备用槽位启动镜像', f'写入 {tablet.slot} 并读回校验']
        work = Work(self.ui, '正在无损安装 macOS', steps, [4, 67, 12, 13, 4], 1, self.stop, lock_power=True, lock_exit=True)
        number = self.number()
        work.next()
        if shrink_plan is not None:
            writable(tablet.disk, True)
            tablet.changed.add('storage')
            lossless.apply(
                shrink_plan,
                confirmed_hold_ms=held_ms,
                battery=tablet.battery(),
                log_fn=work.log,
            )
            tablet.open_storage()
        device = tablet.macos_device
        writable(device, True)
        work.next()
        target = system.System(device, pack.system, lambda name, done, total: work.report(done, total, unit='bytes'))
        try:
            self.put_system(target, work)
            work.next()
            blob, size, identity = seed.for_size(pack.seeds, system.largest_seed(target.bytes, pack.system['image_bytes']))
            blob, identity = seedcfg.apply(blob, identity, settings)
            target.new_store(size, identity)
            image = self.boot_image(blob, number, work)
            target.finish(pack.manifest())
        finally:
            target.close()
        self.write_boot(image, work)
        account = (
            '默认账户 admin / admin，进入桌面后请立即修改密码。'
            if (settings['user'], settings['password']) == (seedcfg.DEFAULT_USER, seedcfg.DEFAULT_PASSWORD)
            else f'账户是 {settings["user"]}，密码是你刚才设置的。'
        )
        self.message(
            '安装完成',
            f'原安卓（槽位 {tablet.android_suffix}）数据完整保留未被修改。\n'
            '重启后会进入开机选单：音量上进 macOS、音量下进原安卓（安全切槽）、电源键进安装与更新。\n\n' + account,
            '重新启动',
        )
        restart()

    def boot_image(self, blob, number, work):
        with bootimage.scratch() as folder:
            size = self.pack.info['kernelcache']['size']
            got = [0]

            def count(more):
                got[0] += more
                work.report(got[0], size * 3)
            volume = self.pack.volume(lambda start, length: self.fetch(start, length, count), folder)
        touch = self.tablet.model.touch
        installer = bootimage.environment(self.pack, INITRD.read_bytes(), touch) if INITRD.exists() else None
        # Dual-slot isolation: when untouched Android resides on the opposite slot, do not embed a stale Android kernel here.
        android = self.tablet.present.android if (self.tablet.present.android and not self.tablet.storage.unixnu) else None
        image = bootimage.build(
            self.pack,
            volume,
            blob,
            number,
            android,
            installer,
            touch,
            lambda done, total: work.report(total + 2 * done, 3 * total),
        )
        part_limit = disk.block_size_bytes(self.tablet.nodes[self.tablet.slot][0])
        need(len(image) <= part_limit, f'最终组合启动镜像 {len(image)} B 超出 {self.tablet.slot} 分区上限 {part_limit} B')
        return image

    def write_boot(self, image, work):
        tablet = self.tablet
        need(tablet.slot != tablet.android_slot, 'refusing to write Android slot')
        work.next()
        node, whole = tablet.nodes[tablet.slot]
        part_bytes = disk.block_size_bytes(node)
        need(len(image) <= part_bytes, f'启动镜像 {len(image)} B 超出 {tablet.slot} 分区上限 {part_bytes} B')
        work.log(f'校验通过：{len(image)} <= {part_bytes} B，正在写入 {tablet.slot} ({node})')
        writable(whole, True)
        writable(node, True)
        tablet.changed.add('boot')
        bootimage.write(node, image, max_bytes=part_bytes)
        disk.mark_successful(whole, tablet.slot)
        work.log(f'{tablet.slot} 写入与读回校验完成（原安卓 {tablet.android_slot} 未改动）')
        work.report(1, 1, force=True)

    def update(self):
        self.fitting()
        self.ready()
        self.network()
        self.do_update()

    def do_update(self):
        tablet, pack = self.tablet, self.pack
        work = Work(self.ui, '正在更新 macOS', ['从苹果下载并写入系统', '核对写入的内容', '制作备用槽位启动镜像', f'写入 {tablet.slot}'],
                    [70, 12, 14, 4], 0, self.stop, lock_power=True, lock_exit=True)
        work.next()
        own = self.own_data()
        need(own, "the user's data on the storage do not belong to the macOS in the boot partition")
        device = tablet.macos_device
        writable(device, True)
        target = system.System(device, pack.system, lambda name, done, total: work.report(done, total, unit='bytes'))
        try:
            self.put_system(target, work)
            work.next()
            image = self.boot_image(*own, work)
            target.finish(pack.manifest())
        finally:
            target.close()
        self.write_boot(image, work)
        self.message('更新好了', '你的 macOS 文件和原安卓数据都保留。点下面的按钮重新启动。', '重新启动')
        restart()

    def newer(self):
        self.network()
        have = self.tablet.present.about.get('version') or '0'
        while True:
            self.ui.show('list', title='正在检查更新…', text='', items=[])
            try:
                info = json.loads(self.web('installer.json', 1 << 16))
                version, size, digest = info['version'], int(info['size']), info['sha256']
                newer = number_of(version) > number_of(have)
                break
            except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
                print('update:', type(error).__name__, error, flush=True)
                if isinstance(error, urllib.error.HTTPError) and error.code == 404:
                    self.message('没有找到新版本', '项目的发布页现在打不开，或者还没有发布过。', back=True)
                    return
            choice = self.ui.choose(
                '检查更新没有成功',
                '连不上 GitHub。换个网络，或者填一个 HTTP 代理再试。',
                [dict(id='again', kind='main', title='再试一次'), dict(id='network', title='换一个网络'), dict(id='proxy', title='填写 HTTP 代理', text=net.proxy())],
                back=True,
            )
            if choice == 'proxy':
                self.proxy()
            elif choice == 'network':
                if self.wifi:
                    self.wifi.leave()
                self.online = False
                self.network()
        if not newer:
            self.message('已经是最新版本', f'现在是 {have}。', back=True)
            return
        lacks = self.tablet.model.lacks(info.get('models') or model.BEFORE)
        if lacks:
            self.message('新版本不适合这台平板', f'有新版本 {version}，但是{lacks}。\n没有下载，平板上什么都没有改。', back=True)
            return
        self.ui.choose(f'有新版本 {version}', info.get('changes', ''), [dict(id='go', kind='main', title='下载并更新', text=f'下载 {size / 1e6:.0f} MB，接着更新。')], back=True)
        work = Work(self.ui, '正在下载新版本', ['下载安装程序'], [1], 0, self.stop, '断网会自动重试。')
        work.next()
        path = Path('/run/installer.img')
        self.image(path, size, digest, work)
        self.run(path)

    def open(self, name, **headers):
        for _ in range(2):
            try:
                if not self.files:
                    with net.fetch(RELEASE) as reply:
                        self.files = {one['name']: one['url'] for one in json.load(reply)['assets']}
                return net.fetch(self.files[name], Accept='application/octet-stream', **headers)
            except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
                print("GitHub's interface:", type(error).__name__, error, flush=True)
                if isinstance(error, (urllib.error.HTTPError, ValueError, KeyError)):
                    break
        return net.fetch(LATEST + name, **headers)

    def web(self, name, most):
        self.files = {}
        with self.open(name) as reply:
            return reply.read(most)

    def image(self, path, size, digest, work):
        path.unlink(missing_ok=True)
        apple.persistent(lambda: self.download('installer.img', path, size, work))
        with open(path, 'rb') as file:
            if hashlib.file_digest(file, 'sha256').hexdigest() != digest:
                raise apple.Invalid('the download is damaged')

    def download(self, name, path, size, work):
        have = path.stat().st_size if path.exists() else 0
        part, place = {'Range': f'bytes={have}-'} if have else {}, self.places.get(name)
        try:
            reply = net.fetch(place, Accept='application/octet-stream', **part) if place else self.open(name, **part)
        except urllib.error.HTTPError as error:
            if place:
                del self.places[name]
                raise OSError('that address of the file does not hold any more') from error
            raise
        self.places[name] = reply.geturl()
        with reply, open(path, 'ab' if reply.status == 206 else 'wb') as out:
            while data := reply.read(1 << 18):
                out.write(data)
                work.report(out.tell(), size, unit='bytes')
        if path.stat().st_size < size:
            raise OSError('the connection ended early')

    def run(self, image):
        root = Path('/run/new')
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir()
        initrd = start_image.boot_parts(image.read_bytes())[2]
        image.unlink()
        (root / 'initrd').write_bytes(initrd)
        with subprocess.Popen(['zstd', '-dcq', root / 'initrd'], stdout=subprocess.PIPE) as plain:
            unpack(plain.stdout, root)
        for name in ('proc', 'sys', 'dev', 'run'):
            (root / name).mkdir(exist_ok=True)
            subprocess.run(['mount', '--bind' if name == 'run' else '--rbind', f'/{name}', root / name], check=True)
        os.environ.update(INSTALLER_INITRD='/initrd', INSTALLER_WISH='update')
        self.ui.program.stdin.close()
        self.ui.program.wait(5)
        os.chroot(root)
        os.chdir('/')
        os.execv('/usr/bin/python3', ['python3', '/opt/installer/installer/tablet/setup.py'])


def main():
    global INITRD
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--pack', type=Path, default=Path('/pack'))
    parser.add_argument('--ui', default='/usr/bin/installer-ui --font /opt/installer/ui.otf')
    args = parser.parse_args()
    INITRD = Path(os.environ.get('INSTALLER_INITRD', INITRD))
    ui = Ui(args.ui.split())
    ui.show('list', title='正在准备…', text='', items=[])
    changed, wish = set(), wished()
    os.environ['INSTALLER_WISH'] = ''
    if wish == 'android':
        part_nodes = disk.nodes()
        cmdline = Path('/proc/cmdline').read_text() if Path('/proc/cmdline').is_file() else ''
        _, target = disk.detect_slots(part_nodes, words(cmdline))
        slot_switch.switch_to_slot(target, part_nodes, preserve_android_suffix=target)
        restart()
    while True:
        try:
            pack = bootimage.Pack(args.pack) if (args.pack / 'pack.json').exists() else None
            tablet = Tablet()
            tablet.changed = changed
            installer = Installer(ui, tablet, pack)
            while True:
                try:
                    if wish:
                        wish = ''
                        installer.touch_self_test()
                        installer.asked()
                    installer.home()
                except Back:
                    pass
                except ExitAndroid:
                    installer.exit_to_android()
        except SystemExit:
            raise
        except Exception as error:
            traceback.print_exc()
            sys.stderr.flush()
            if isinstance(error, apple.Invalid):
                text = '下载的内容没有通过校验，没有使用它。再试一次；还是这样就换个网络。'
            elif isinstance(error, Refused):
                text = '安全门禁已拦截本次操作：'
            elif isinstance(error, OSError):
                text = '网络断了太久，或者存储出错。已经写好的部分会留着，可以从那里接着来。'
            else:
                text = '出现了没有预料到的错误。'
            if not changed:
                text += '\n平板上什么都没有改（原安卓完整保留）。'
            elif 'boot' not in changed:
                text += '\n启动分区还没有写，原安卓未受影响。'
            else:
                text += '\n当前备用启动槽位已写过；请先不要重启，点“回到开始”复核。'
            choice = ui.choose(
                '没有完成',
                f'{text}\n\n{type(error).__name__}: {error}'[:500],
                [
                    dict(id='again', kind='main', title='回到开始'),
                    dict(id='exit_android', title='安全退出并切回原安卓'),
                    dict(id='restart', title='重新启动'),
                ],
            )
            if choice == 'exit_android':
                try:
                    part_nodes = disk.nodes()
                    _, target = disk.detect_slots(part_nodes, words(model.said()))
                    slot_switch.switch_to_slot(target, part_nodes, preserve_android_suffix=target)
                except Exception as sw_err:
                    print('exit_android failed:', sw_err, flush=True)
                restart()
            if choice == 'restart':
                restart()


if __name__ == '__main__':
    main()
