#!/usr/bin/env python3
"""Select, validate, and materialise the liuqin hardware profile at build or preflight time.

This repository defaults to the 8 GB + 128 GB Tianma (`m81_36_02_0a`, `touch-fw=1`)
lossless dual-system profile (`board.toml` + `variants/8gb.toml`). The 12 GB + 256 GB
CSOT (`m81_42_02_0b`, `touch-fw=0`) reference profile lives in `variants/12gb.toml`
and `variants/12gb/MemoryMapLib.c` and is selected with `LIUQIN_RAM_GB=12` (`--ram 12gb`).

Also provides `validate_hardware_gate()` so build workflows, the installer, and test
harnesses enforce hard anti-misflash checks (blocking 12 GB parameters on 8 GB
hardware or CSOT `m81_42_02_0b` panels on Tianma `touch-fw=1` locked builds).
"""
import argparse
import json
import os
import shutil
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VARIANTS = {'8': 'variants/8gb.toml', '12': 'variants/12gb.toml'}
MEMORY_MAPS = {'8': 'variants/8gb/MemoryMapLib.c', '12': 'variants/12gb/MemoryMapLib.c'}
MEMORY_MAP = 'firmware/Platforms/Xiaomi/liuqinPkg/Library/MemoryMapLib/MemoryMapLib.c'
GATE_CONFIG = 'configs/liuqin_8g_tianma_lossless.toml'

PANEL_TO_TOUCH_FW = {
    'm81_42_02_0b': 0,  # CSOT
    'm81_36_02_0a': 1,  # Tianma
}


class HardwareGateError(ValueError):
    """Raised when target hardware or build parameters violate anti-misflash rules."""


def ram(ram_value=None):
    value = str(ram_value if ram_value is not None else os.environ.get('LIUQIN_RAM_GB', '8')).strip().lower()
    if value.endswith('gb'):
        value = value[:-2]
    if value not in ('8', '12'):
        raise SystemExit(f"liuqin variant: LIUQIN_RAM_GB must be 8 or 12, got {value!r}")
    return value


def touch_fw_value(touch_fw=None):
    raw = touch_fw if touch_fw is not None else os.environ.get('LIUQIN_TOUCH_FW')
    if raw is None or str(raw).strip() == '':
        return None
    val = str(raw).strip()
    if val not in ('0', '1'):
        raise SystemExit(f"liuqin variant: touch_fw must be 0 or 1, got {raw!r}")
    return int(val)


def data_gib_value(data_gib=None):
    raw = data_gib if data_gib is not None else os.environ.get('LIUQIN_DATA_GIB')
    if raw is None or str(raw).strip() == '':
        return None
    try:
        val = int(str(raw).strip())
    except ValueError as exc:
        raise SystemExit(f"liuqin variant: data_gib must be an integer, got {raw!r}") from exc
    if val < 12 or val > 480:
        raise SystemExit(f"liuqin variant: data_gib must be between 12 and 480, got {val}")
    return val


def load_gate_policy(repo=REPO):
    return tomllib.loads((Path(repo) / GATE_CONFIG).read_text())


def _parse_int_strict(value, label, *, suffix=''):
    if value is None or isinstance(value, bool):
        raise HardwareGateError(f"缺少或非法{label}: {value!r}")
    text = str(value).strip().lower()
    if not text:
        raise HardwareGateError(f"缺少或为空的{label}: {value!r}")
    if suffix and text.endswith(suffix):
        text = text.removesuffix(suffix).strip()
    if not text:
        raise HardwareGateError(f"非法{label}: {value!r}")
    try:
        return int(text)
    except (ValueError, TypeError) as exc:
        raise HardwareGateError(f"非法{label}: {value!r}") from exc


def validate_hardware_gate(
    *,
    device=None,
    detected_ram_gb=None,
    detected_panel=None,
    target_ram_gb=None,
    target_touch_fw=None,
    lock_tianma=True,
    repo=REPO,
):
    """Hard-block missing/mismatched device, RAM build parameters, or panel/touch-fw pairing (fail-closed)."""
    policy = load_gate_policy(repo)
    hw = policy['hardware']
    if device is None or str(device).strip() == '':
        raise HardwareGateError(f"缺少机型标识: {device!r}，拒绝放行")
    if str(device).strip() != hw['device']:
        raise HardwareGateError(f"机型不匹配：检测到 {device!r}，仅允许 {hw['device']!r}")
    det_ram = _parse_int_strict(detected_ram_gb, '实机内存参数', suffix='gb')
    tgt_ram = _parse_int_strict(target_ram_gb, '目标内存参数', suffix='gb')
    if det_ram not in (8, 12) or tgt_ram not in (8, 12):
        raise HardwareGateError(f"不支持的内存规格: detected={det_ram}GB, target={tgt_ram}GB")
    if det_ram != tgt_ram:
        raise HardwareGateError(
            f"内存参数误配硬拦截：当前设备为 {det_ram} GB，但目标配置/镜像为 {tgt_ram} GB（错刷高内存表会导致启动崩溃）"
        )
    if detected_panel is None or not str(detected_panel).strip():
        raise HardwareGateError(f"缺少屏幕面板 ID: {detected_panel!r}，拒绝刷入以避免触控反向")
    panel_text = str(detected_panel).strip()
    panel_key = next((p for p in PANEL_TO_TOUCH_FW if p in panel_text), '')
    if not panel_key:
        raise HardwareGateError(f"无法识别的屏幕面板 ID: {detected_panel!r}，拒绝刷入以避免触控反向")
    if lock_tianma and (panel_key in hw.get('forbidden_panels', []) or panel_key != hw['panel_id']):
        raise HardwareGateError(
            f"面板防误刷硬拦截：检测到华星/非天马面板 {panel_key}，禁止刷入天马专版（touch-fw=1）构建"
        )
    tgt_fw = _parse_int_strict(target_touch_fw, '触控固件参数')
    if tgt_fw not in (0, 1):
        raise HardwareGateError(f"非法触控固件参数: target_touch_fw={target_touch_fw!r}（仅允许 0 或 1）")
    expected_fw = PANEL_TO_TOUCH_FW[panel_key]
    if tgt_fw != expected_fw:
        raise HardwareGateError(
            f"触控固件参数与面板冲突：面板 {panel_key} 必须使用 touch-fw={expected_fw}，禁止使用 touch-fw={tgt_fw}"
        )
    return {
        'device': str(device).strip(),
        'ram_gb': det_ram,
        'panel_id': panel_key,
        'touch_fw': expected_fw,
    }


def _merge(destination, source):
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(destination.get(key), dict):
            _merge(destination[key], value)
        else:
            destination[key] = value


def board_for(repo=REPO, ram_gb=None, touch_fw=None, data_gib=None):
    """Return board.toml with the selected variant and explicit overrides merged in."""
    repo = Path(repo)
    ram_gb = ram(ram_gb)
    tfw = touch_fw_value(touch_fw)
    dgib = data_gib_value(data_gib)
    board = tomllib.loads((repo / 'board.toml').read_text())
    override = tomllib.loads((repo / VARIANTS[ram_gb]).read_text())
    variant = override.pop('variant', {})
    _merge(board, override)
    chosen_fw = tfw if tfw is not None else variant.get('touch_fw')
    if chosen_fw is not None:
        wanted = f"touch-fw={int(chosen_fw)}"
        arguments = board.get('payload', {}).get('kernel_args', [])
        replaced = [wanted if item.startswith('touch-fw=') else item for item in arguments]
        if replaced == arguments and wanted not in arguments:
            raise SystemExit('liuqin variant: board.toml has no touch-fw= argument to replace')
        board['payload']['kernel_args'] = replaced
    if dgib is not None:
        board.setdefault('payload', {}).setdefault('runtime', {})['data_gib'] = dgib
    return board


def memory_map_path(repo=REPO, ram_gb=None):
    repo = Path(repo)
    ram_gb = ram(ram_gb)
    return repo / MEMORY_MAPS[ram_gb]


def touch_firmware_path(repo=REPO, ram_gb=None, touch_fw=None):
    repo = Path(repo)
    board = board_for(repo, ram_gb, touch_fw=touch_fw)
    fw = next((a.split('=', 1)[1] for a in board['payload']['kernel_args'] if a.startswith('touch-fw=')), '1')
    return repo / 'firmware/novatek' / ('novatek_nt36532_m81_fw_tm.bin' if fw == '1' else 'novatek_nt36532_m81_fw_csot.bin')


def _key(name):
    return json.dumps(name)


def _value(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return '[' + ', '.join(_value(item) for item in value) + ']'
    raise TypeError(f'unsupported TOML value: {value!r}')


def toml_text(board):
    """Serialise the board dictionary (tables, scalar arrays and arrays of tables)."""
    lines = []

    def table(path, data):
        scalars = [(k, v) for k, v in data.items() if not isinstance(v, (dict, list)) or
                   (isinstance(v, list) and not (v and all(isinstance(x, dict) for x in v)))]
        children = [(k, v) for k, v in data.items() if isinstance(v, dict)]
        arrays = [(k, v) for k, v in data.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
        if path:
            lines.append('[' + '.'.join(_key(part) for part in path) + ']')
        for k, v in scalars:
            lines.append(f'{_key(k)} = {_value(v)}')
        if path or scalars:
            lines.append('')
        for k, v in children:
            table(path + [k], v)
        for k, items in arrays:
            for item in items:
                array_table(path + [k], item)

    def array_table(path, data):
        lines.append('[[' + '.'.join(_key(part) for part in path) + ']]')
        for k, v in data.items():
            if not isinstance(v, (dict, list)) or (isinstance(v, list) and not (v and all(isinstance(x, dict) for x in v))):
                lines.append(f'{_key(k)} = {_value(v)}')
        children = [(k, v) for k, v in data.items() if isinstance(v, dict)]
        arrays = [(k, v) for k, v in data.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
        lines.append('')
        for k, v in children:
            table(path + [k], v)
        for k, items in arrays:
            for item in items:
                array_table(path + [k], item)

    table([], board)
    text = '\n'.join(lines).rstrip() + '\n'
    if tomllib.loads(text) != board:
        raise SystemExit('liuqin variant: generated board.toml does not round-trip')
    return text


def prepare(repo, ram_gb, destination, touch_fw=None, data_gib=None):
    """Create a device overlay for the selected variant/overrides and return its path."""
    repo = Path(repo).resolve()
    ram_gb = ram(ram_gb)
    wanted_board = board_for(repo, ram_gb, touch_fw=touch_fw, data_gib=data_gib)
    default_board = tomllib.loads((repo / 'board.toml').read_text())
    wanted_map = memory_map_path(repo, ram_gb).read_text()
    default_map = (repo / MEMORY_MAP).read_text()
    if wanted_board == default_board and wanted_map == default_map:
        return repo
    destination = Path(destination).resolve()
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    skip = {'.git', '.cache', 'build', 'docs', 'reports', '.github'}
    for entry in sorted(repo.iterdir()):
        if entry.name in skip:
            continue
        target = destination / entry.name
        if entry.name in ('scripts', 'firmware'):
            shutil.copytree(entry, target, ignore=shutil.ignore_patterns('__pycache__', '.DS_Store'))
        elif entry.is_dir() or entry.is_file():
            target.symlink_to(entry.resolve())
    (destination / 'board.toml').unlink(missing_ok=True)
    (destination / 'board.toml').write_text(toml_text(wanted_board))
    (destination / 'unixnu.lock').unlink(missing_ok=True)
    shutil.copy2(repo / 'unixnu.lock', destination / 'unixnu.lock')
    (destination / MEMORY_MAP).write_text(wanted_map)
    cache = destination / '.cache'
    cache.mkdir()
    for name in ('firmware', 'liuqin-wifi'):
        source = repo / '.cache' / name
        source.mkdir(parents=True, exist_ok=True)
        (cache / name).symlink_to(source)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ram', help='RAM variant: 8 (default) or 12; defaults to LIUQIN_RAM_GB or 8')
    parser.add_argument('--touch-fw', help='Touch firmware override: 1 (Tianma, default on 8GB) or 0 (CSOT)')
    parser.add_argument('--data-gib', nargs='?', const='__QUERY__',
                        help='macOS Data seed size in GiB (or omit value to query configured data_gib)')
    parser.add_argument('--print-data-gib', action='store_true', dest='query_data_gib',
                        help="print the selected variant's payload data size")
    parser.add_argument('--prepare', type=Path, metavar='DIR', help='write the variant device overlay and print its path')
    args = parser.parse_args()
    ram_gb = ram(args.ram)
    dgib_override = None if args.data_gib in (None, '__QUERY__') else args.data_gib
    query = args.query_data_gib or args.data_gib == '__QUERY__'
    if args.prepare:
        print(prepare(REPO, ram_gb, args.prepare, touch_fw=args.touch_fw, data_gib=dgib_override))
    elif query:
        print(board_for(REPO, ram_gb, touch_fw=args.touch_fw, data_gib=dgib_override)['payload']['runtime']['data_gib'])
    else:
        parser.error('choose --prepare DIR or --data-gib')


if __name__ == '__main__':
    main()
