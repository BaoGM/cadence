# SPDX-License-Identifier: GPL-3.0-only
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile


ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / 'vendor/windows-runtime'
MANIFEST = Path(__file__).with_name('windows-runtime.json')

# Video is decoded by PyAV. Qt only needs its native Windows audio backend.
UNUSED_QT_VIDEO = frozenset({
    'PySide6/plugins/multimedia/ffmpegmediaplugin.dll',
    'PySide6/avcodec-63.dll', 'PySide6/avformat-63.dll', 'PySide6/avutil-61.dll',
    'PySide6/swresample-7.dll', 'PySide6/swscale-10.dll',
})


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_tls_privacy(path):
    # MSVC may embed absolute paths in both __FILE__ strings and CodeView records.
    data = path.read_bytes().replace(b'\0', b'').replace(b'\\', b'/')
    if re.search(rb'(?i)(?:[a-z]:/+users|/home|/users)/+[^/]+/', data):
        raise ValueError(f'Personal build path in {path.name}')


def substitute_runtime(binaries):
    expected = json.loads(MANIFEST.read_text(encoding='utf-8'))['files']
    found = set()
    result = []
    for dest, original, kind in binaries:
        name = Path(dest).as_posix()
        if name in expected:
            entry = expected[name]
            source = VENDOR / name if entry['component'] == 'OpenSSL' else Path(original)
            if not source.is_file() or sha256(source) != entry['sha256']:
                raise RuntimeError(f'Windows runtime input missing or incompatible: {name}')
            if entry['component'] == 'OpenSSL':
                check_tls_privacy(source)
            original = str(source)
            found.add(name)
        result.append((dest, original, kind))
    missing = sorted(expected.keys() - found)
    if missing:
        raise RuntimeError(f'Missing Windows runtime entries: {missing}')
    if not UNUSED_QT_VIDEO <= found or 'PySide6/plugins/multimedia/windowsmediaplugin.dll' not in found:
        raise RuntimeError('Review the Qt multimedia backends before changing the runtime')

    # PyInstaller also discovers delvewheel DLLs at the bundle root. Keep the
    # canonical copy loaded by av/__init__.py when the source file is identical.
    av_dlls = {Path(dest).name: Path(source).resolve() for dest, source, _ in result
               if Path(dest).parent == Path('av.libs') and Path(dest).suffix.lower() == '.dll'}
    filtered = []
    for dest, source, kind in result:
        path = Path(dest)
        if path.as_posix() in UNUSED_QT_VIDEO:
            continue
        if path.parent == Path('.') and av_dlls.get(path.name) == Path(source).resolve():
            continue
        filtered.append((dest, source, kind))
    return filtered


def prepare_tls(folder):
    files = json.loads(MANIFEST.read_text(encoding='utf-8'))['files']
    VENDOR.mkdir(parents=True, exist_ok=True)
    for name, entry in files.items():
        if entry['component'] != 'OpenSSL':
            continue
        source = folder / name
        target = VENDOR / name
        if sha256(source) != entry['sha256']:
            raise ValueError(f'OpenSSL input checksum mismatch: {name}')
        check_tls_privacy(source)
        if target.is_file() and sha256(target) == entry['sha256']:
            continue
        with tempfile.TemporaryDirectory(dir=VENDOR) as temporary:
            copy = Path(temporary) / name
            shutil.copyfile(source, copy)
            copy.replace(target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--tls', type=Path, required=True)
    prepare_tls(parser.parse_args().tls)
