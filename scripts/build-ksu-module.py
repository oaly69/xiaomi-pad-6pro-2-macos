#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Package `android-ksu-module/` into `liuqin-macos-ksu-companion.zip` without committing binaries.

Single-source contract bundling:
  - Copies `scripts/receipt_contract.py` -> `bin/receipt_contract.py`
  - Copies `configs/liuqin_8g_tianma_lossless.toml` -> `bin/liuqin_8g_tianma_lossless.toml`
  - Optionally injects static `aarch64` `f2fs-shrink` via `--f2fs-shrink PATH` (never committed to Git).
"""
import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MODULE_SRC = REPO / 'android-ksu-module'
DEFAULT_OUT = REPO / 'build' / 'liuqin-macos-ksu-companion.zip'
SHARED_FILES = (
    (REPO / 'scripts/receipt_contract.py', 'bin/receipt_contract.py', 0o755),
    (REPO / 'configs/liuqin_8g_tianma_lossless.toml', 'bin/liuqin_8g_tianma_lossless.toml', 0o644),
    (REPO / 'installer/tablet/slot_switch.py', 'bin/slot_switch.py', 0o755),
    (REPO / 'installer/tablet/disk.py', 'bin/disk.py', 0o644),
)
EXEC_SUFFIXES = ('.sh',)


def _write_zip_bytes(zf, arcname, data, mode):
    info = zipfile.ZipInfo(arcname)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (mode & 0o7777) << 16
    zf.writestr(info, data)


def build_zip(output_path=DEFAULT_OUT, *, f2fs_shrink=None):
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    files_added = []

    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(MODULE_SRC.rglob('*')):
            if not path.is_file():
                continue
            rel = path.relative_to(MODULE_SRC).as_posix()
            if rel.startswith('bin/f2fs-shrink') or '__pycache__' in path.parts or rel.endswith('.pyc'):
                continue
            mode = 0o755 if (rel.endswith(EXEC_SUFFIXES) or rel.startswith('bin/')) else 0o644
            _write_zip_bytes(zf, rel, path.read_bytes(), mode)
            files_added.append(rel)

        for src, arc, mode in SHARED_FILES:
            if not src.is_file():
                raise FileNotFoundError(f'missing shared source file: {src}')
            _write_zip_bytes(zf, arc, src.read_bytes(), mode)
            files_added.append(arc)

        shrink_injected = False
        if f2fs_shrink is not None:
            shrink_path = Path(f2fs_shrink)
            if not shrink_path.is_file():
                raise FileNotFoundError(f'--f2fs-shrink file not found: {shrink_path}')
            _write_zip_bytes(zf, 'bin/f2fs-shrink', shrink_path.read_bytes(), 0o755)
            files_added.append('bin/f2fs-shrink')
            shrink_injected = True

    data = out.read_bytes()
    return {
        'zip_path': str(out),
        'size_bytes': len(data),
        'sha256': hashlib.sha256(data).hexdigest(),
        'f2fs_shrink_injected': shrink_injected,
        'files': sorted(files_added),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-o', '--output', default=str(DEFAULT_OUT))
    parser.add_argument('--f2fs-shrink', default=None, help='optional static aarch64 f2fs-shrink binary to inject')
    parser.add_argument('--manifest', default=None, help='optional JSON manifest output path')
    args = parser.parse_args()

    result = build_zip(args.output, f2fs_shrink=args.f2fs_shrink)
    if args.manifest:
        mp = Path(args.manifest)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result['f2fs_shrink_injected']:
        print('NOTE: static aarch64 f2fs-shrink was not injected (expected until Stage 5 CI or local cross-build).', file=sys.stderr)


if __name__ == '__main__':
    main()
