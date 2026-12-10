# SPDX-License-Identifier: GPL-3.0-only
"""Prepare hash-pinned Windows build inputs from a dependency release or local copies."""
import argparse
import json
from pathlib import Path
import re
import tempfile
import urllib.request

from build_inputs import SOURCE, sha256
from fetch_ffmpeg import EXECUTABLE_SHA256, provision
from fetch_release_inputs import extract
from windows_runtime import prepare_tls


BASE = 'https://github.com/BaoGM/cadence/releases/download/'
PACKAGING = Path(__file__).resolve().parent
NAMES = {'runtime': 'Cadence-Windows-runtime.zip', 'sources': 'Cadence-build-sources.zip'}


def read_pins():
    pins = json.loads((PACKAGING / 'windows-inputs.json').read_bytes())
    for key, filename in NAMES.items():
        entry = pins[key]
        if (entry['name'] != filename or not re.fullmatch('[0-9a-f]{64}', entry['sha256'])
                or not 0 < entry['bytes'] <= 2_000_000_000):
            raise ValueError('Invalid Windows dependency pin')
    if pins['tag'] != 'build-inputs-' + pins['sources']['sha256'][:16]:
        raise ValueError('Windows dependency tag does not match source archive')
    return pins


def get_archive(pins, key, directory, temporary):
    entry = pins[key]
    name = NAMES[key]
    if directory is None:
        path = temporary / name
        url = BASE + pins['tag'] + '/' + name
        with urllib.request.urlopen(url, timeout=120) as src, path.open('xb') as dst:
            if not src.geturl().startswith('https://'):
                raise ValueError('Expected an HTTPS download')
            remaining = entry['bytes']
            while block := src.read(1024 * 1024):
                remaining -= len(block)
                if remaining < 0:
                    raise ValueError('Windows dependency exceeds expected size')
                dst.write(block)
    else:
        path = directory / name
    if path.stat().st_size != entry['bytes'] or sha256(path) != entry['sha256']:
        raise ValueError(f'Windows dependency integrity check failed for {name}')
    return path


def runtime_files(sources, pins):
    files = {k: h for k, h in sources.items() if k.startswith((
        'OpenSSL-Cadence/', 'Notices/OpenSSL-Cadence/', 'Notices/FFmpeg-export/',
        'FFmpeg-export/supplementary-notices/'))}
    runtime = json.loads((PACKAGING / 'windows-runtime.json').read_bytes())['files']
    for name in ('libcrypto-3-x64.dll', 'libssl-3-x64.dll'):
        files[name] = runtime[name]['sha256']
    files['ffmpeg.exe'] = EXECUTABLE_SHA256
    files['SOURCES.txt'] = pins['source_notice_sha256']
    return files


def prepare(directory=None, runtime_only=False):
    pins = read_pins()
    sources = json.loads((PACKAGING / 'third-party.lock.json').read_bytes())['files']
    deps = SOURCE / '.deps'
    deps.mkdir(exist_ok=True)
    destination = deps / 'release-inputs'
    if not runtime_only and destination.exists():
        raise FileExistsError('Use a fresh .deps/release-inputs directory')
    with tempfile.TemporaryDirectory(dir=deps) as tmp:
        temp = Path(tmp)
        runtime = temp / 'runtime'
        extract(get_archive(pins, 'runtime', directory, temp), runtime, runtime_files(sources, pins))
        if not runtime_only:
            archive = get_archive(pins, 'sources', directory, temp)
            extract(archive, temp / 'sources', sources)
        prepare_tls(runtime)
        provision(SOURCE / 'vendor/ffmpeg.exe', corrected=runtime / 'ffmpeg.exe')
        if not runtime_only:
            (temp / 'sources').rename(destination)
    print('Windows build dependencies verified.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets-dir', type=Path, help='Local directory containing the pinned ZIP files')
    parser.add_argument('--runtime-only', action='store_true', help='Skip sources for a local test build')
    options = parser.parse_args()
    prepare(options.assets_dir, options.runtime_only)
