# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Which Xiaomi Pad 6 Pro this is, and whether an installer has a macOS build matching its RAM and panel.

This fork targets the 8 GB + 128 GB + Tianma (`m81_36_02_0a`, `touch-fw=1`) configuration by default.
When a build or runtime gate locks `touch=[1]` (Tianma-only build), CSOT (`m81_42_02_0b`, `touch-fw=0`)
or unknown panels are hard-blocked before any storage or boot partition write can occur."""
import re
from pathlib import Path

GIB = 1 << 30
# The panel's name as the bootloader gives it -> the number of its touch firmware (touch-fw= of the kernel), and what people call it.
PANELS = {'m81_42_02_0b': (0, '华星屏'), 'm81_36_02_0a': (1, '天马屏')}
PLACES = (
    '/proc/cmdline',
    '/proc/bootconfig',
    '/proc/device-tree/chosen/bootargs',
    '/proc/device-tree/chosen/liuqin,abl-bootargs',
    '/proc/device-tree/chosen/liuqin,abl-bootconfig',
)
OWN = (8, 128, 1)           # primary target of this fork: 8 GB + 128 GB + Tianma (touch-fw=1)
BEFORE = dict(memory=[8], touch=[1])


def said(places=PLACES):
    """What the bootloader said: on the command line, in bootconfig, or in the device tree."""
    text = b''
    for place in places:
        try:
            text += Path(place).read_bytes() + b'\0'
        except OSError:
            continue
    return text.replace(b'\0', b' ').decode('utf-8', 'replace')


class Model:
    def __init__(self, memory, storage, text):
        """MEMORY and STORAGE in bytes, as Linux sees them; TEXT is what said() gives."""
        self.memory = 12 if 10 * GIB < memory <= 12 * GIB else 8 if 6 * GIB < memory <= 8 * GIB else None
        self.seen = memory
        self.storage = min((64, 128, 256, 512, 1024), key=lambda size: abs(size * 10 ** 9 - storage))
        found = re.search(r'dsi_display0\s*=\s*"?([^\s":]+)', text)
        self.panel_raw = found[1] if found else ''
        self.panel = next((name for name in PANELS if name in self.panel_raw), self.panel_raw) if self.panel_raw else ''
        self.touch = PANELS[self.panel][0] if self.panel in PANELS else None

    def __str__(self):
        memory = f'{self.memory} GB 内存' if self.memory else f'{self.seen / GIB:.1f} GB 内存（没见过）'
        panel = PANELS[self.panel][1] if self.panel in PANELS else f'没见过的屏幕 {self.panel}' if self.panel else \
            next(name for number, name in PANELS.values() if number == self.touch) if self.touch is not None else '屏幕型号读不到'
        return f'{memory}、{self.storage} GB 存储、{panel}'

    @property
    def community(self):
        return (self.memory, self.storage, self.touch) != OWN

    def lacks(self, models):
        """Why an installer for MODELS, {memory: sizes, touch: panels}, has nothing for this tablet; '' if it has."""
        if self.memory not in models['memory']:
            return '里面没有适合这种内存的版本（严禁混刷 8 GB / 12 GB 参数）'
        if self.touch not in models['touch']:
            if self.panel == 'm81_42_02_0b':
                return '检测到华星屏（m81_42_02_0b），禁止刷入天马专版（touch-fw=1），以免触控左右颠倒'
            return '里面没有适合这种屏幕的版本' if self.panel else '读不到屏幕型号，没法确定该装哪一种'
        return ''
