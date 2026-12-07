# SPDX-License-Identifier: GPL-3.0-only
"""Reproduce the exact local FFmpeg from its pinned upstream archive and Git pack delta."""
import argparse
import io
import mmap
import zlib
import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path


EXECUTABLE_SHA256 = '759a2eafe58ef8d705f51b68686f447e85795acf8b891497e7218a89eea08722'
MANIFEST = Path(__file__).with_name('ffmpeg-delta.json')


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check(path, expected):
    actual = sha256(path)
    if actual != expected:
        raise ValueError(f'SHA-256 incorrect for {path.name}: got {actual}, expected {expected}')


def size_header(stream):
    value = 0
    for shift in range(0, 63, 7):
        byte = stream.read(1)
        if not byte:
            break
        value |= (byte[0] & 127) << shift
        if byte[0] < 128:
            return value
    raise ValueError('Invalid Git delta size header')


def optional_bytes(stream, mask, count):
    value = 0
    for index in range(count):
        if mask & (1 << index):
            byte = stream.read(1)
            if not byte:
                raise ValueError('Truncated Git delta')
            value |= byte[0] << (8 * index)
    return value


def apply_delta(source, patch, target):
    instructions = io.BytesIO(zlib.decompress(patch.read_bytes()))
    source_size = size_header(instructions)
    expected_size = size_header(instructions)
    if source.stat().st_size != source_size:
        raise ValueError('Unexpected base length')
    written = 0
    with (
        source.open('rb') as src,
        mmap.mmap(src.fileno(), 0, access=mmap.ACCESS_READ) as data,
        target.open('wb') as out,
    ):
        while opcode := instructions.read(1):
            op = opcode[0]
            if op & 128:
                # Git's copy instruction selects up to four offset bytes and three length bytes.
                offset = optional_bytes(instructions, op, 4)
                length = optional_bytes(instructions, op >> 4, 3) or 65536
                block = data[offset:offset + length]
            else:
                length = op
                block = instructions.read(length)
            written += length
            if not length or len(block) != length or written > expected_size:
                raise ValueError('Invalid Git delta block')
            out.write(block)
        if written != expected_size:
            raise ValueError('Unexpected reconstructed length')


def extract_upstream(config, archive, source):
    check(archive, config['archive_sha256'])
    with zipfile.ZipFile(archive) as packed:
        with packed.open(config['archive_member']) as src, source.open('wb') as dst:
            shutil.copyfileobj(src, dst)


def provision(target, original=None, archive=None, corrected=None):
    manifest = MANIFEST
    target = target.resolve()
    config = json.loads(manifest.read_text(encoding='utf-8'))
    if config['target_sha256'] != EXECUTABLE_SHA256:
        raise ValueError('Unexpected FFmpeg delta target')
    current = sha256(target) if target.is_file() else None
    if current == config['target_sha256']:
        return 'existing-target'
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='ffmpeg-provision-') as name:
        temp = Path(name)
        out = temp / 'corrected.exe'
        if corrected:
            shutil.copyfile(corrected, out)
            route = 'verified-target-copy'
        else:
            delta = manifest.parent / config['delta_file']
            check(delta, config['delta_sha256'])
            if original:
                source = original.resolve()
                route = 'local-original'
            elif archive is None and current == config['source_sha256']:
                source = target
                route = 'existing-original'
            else:
                if archive:
                    packed = archive.resolve()
                    route = 'local-archive'
                else:
                    packed = temp / 'upstream.zip'
                    with urllib.request.urlopen(config['archive_url'],timeout=120) as net, packed.open('wb') as file:
                        shutil.copyfileobj(net,file)
                    route = 'upstream-download'
                source = temp / 'original.exe'
                extract_upstream(config, packed, source)
            check(source, config['source_sha256'])
            apply_delta(source, delta, out)
        check(out, config['target_sha256'])
        os.replace(out,target)
    return route


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', type=Path, default=Path(__file__).resolve().parents[1] / 'vendor' / 'ffmpeg.exe')
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument('--original',type=Path)
    inputs.add_argument('--archive',type=Path)
    inputs.add_argument('--corrected',type=Path)
    args = parser.parse_args()
    provision(args.target, args.original, args.archive, args.corrected)
    print(args.target)


if __name__ == '__main__':
    main()
