#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Automated LVGL --headless self-test for Stage 3 touch installer UI.

Verifies:
  1. Two-point touch direction self-test normal pass (`touch_ok`).
  2. Two-point touch direction self-test X-axis mirror hard block (`touch_reversed`).
  3. 2-second hold-to-confirm: releasing after 1000 ms does NOT trigger `go`; holding >= 2000 ms triggers `go`.
  4. Low battery (< 50%, not charging) `disabled=true` hold button ignores a 2200 ms hold.
"""
import argparse
import json
import select
import subprocess
import sys
import time
from pathlib import Path


class HeadlessUI:
    def __init__(self, ui_bin, font_path):
        self.proc = subprocess.Popen(
            [str(ui_bin), '--headless', '--font', str(font_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + '\n')
        self.proc.stdin.flush()

    def recv(self, timeout=2.0):
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
        if not ready:
            return None
        line = self.proc.stdout.readline()
        return json.loads(line) if line else None

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ui', type=Path, required=True)
    parser.add_argument('--font', type=Path, required=True)
    args = parser.parse_args()

    # 1. Touch self-test normal pass (left-top then right-top)
    ui = HeadlessUI(args.ui, args.font)
    try:
        ui.send({'page': 'touch_test', 'title': '触控方向自检', 'text': '依次点击', 'left_label': '左上靶点', 'right_label': '右上靶点'})
        ui.send({'wait': 100})
        ui.send({'tap': '左上靶点'})
        ui.send({'wait': 100})
        assert ui.recv(0.3) is None, 'left target alone must not finish self-test'
        ui.send({'tap': '右上靶点'})
        ui.send({'wait': 100})
        ans = ui.recv(1.0)
        assert ans and ans.get('id') == 'touch_ok', f'expected touch_ok, got {ans}'
        print('PASS: touch_test normal pass')
    finally:
        ui.close()

    # 2. Touch self-test X-axis mirror hard block (right-top tapped first)
    ui = HeadlessUI(args.ui, args.font)
    try:
        ui.send({'page': 'touch_test', 'title': '触控方向自检', 'text': '依次点击', 'left_label': '左上靶点', 'right_label': '右上靶点'})
        ui.send({'wait': 100})
        ui.send({'tap': '右上靶点'})
        ui.send({'wait': 100})
        ans = ui.recv(1.0)
        assert ans and ans.get('id') == 'touch_reversed', f'expected touch_reversed, got {ans}'
        print('PASS: touch_test X-axis mirror block')
    finally:
        ui.close()

    # 3. 2-second hold confirmation: 1s release cancels, 2.1s hold confirms
    ui = HeadlessUI(args.ui, args.font)
    try:
        caption = '按住 2 秒开始无损缩容并安装'
        ui.send({'page': 'hold', 'title': '确认写入', 'text': 'sector summary', 'button': caption, 'hold_ms': 2000, 'disabled': False})
        ui.send({'wait': 100})
        ui.send({'press': caption})
        ui.send({'wait': 1000})
        ui.send({'release': 1})
        ui.send({'wait': 1200})
        early = ui.recv(0.3)
        assert early is None, f'1s hold release must NOT trigger go, got {early}'
        ui.send({'press': caption})
        ui.send({'wait': 2100})
        ans = ui.recv(1.0)
        assert ans and ans.get('id') == 'go' and ans.get('held_ms', 0) >= 2000, f'expected go after 2.1s hold, got {ans}'
        print(f'PASS: hold_confirm (1s canceled, {ans["held_ms"]}ms confirmed)')
    finally:
        ui.close()

    # 4. Low battery (<50% not charging) disabled=true hard block
    ui = HeadlessUI(args.ui, args.font)
    try:
        caption = '按住 2 秒开始无损缩容并安装'
        ui.send({'page': 'hold', 'title': '确认写入', 'text': 'low battery', 'button': caption, 'hold_ms': 2000, 'disabled': True})
        ui.send({'wait': 100})
        ui.send({'press': caption})
        ui.send({'wait': 2200})
        ui.send({'release': 1})
        ans = ui.recv(0.3)
        assert ans is None, f'disabled low-battery hold button must NOT trigger go, got {ans}'
        print('PASS: hold_confirm disabled low-battery hard block')
    finally:
        ui.close()

    print('ALL HEADLESS LVGL UI TESTS PASSED')


if __name__ == '__main__':
    main()
