# SPDX-License-Identifier: GPL-3.0-only
import argparse
import json
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
import urllib.parse
import urllib.request
import zipfile

from build_inputs import SOURCE, sha256, verify_tree


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != 'https' or target.netloc not in (
                'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'):
            raise ValueError('Unexpected dependency redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, archive, limit):
    # GitHub signs its own redirects. Never accept a signed URL as user input.
    if (not re.fullmatch(r'https://github\.com/[\w.-]+/[\w.-]+/releases/download/[\w.-]+/[\w.-]+', url, re.ASCII)
            or any(p in ('.', '..') for p in url.split('/'))):
        raise ValueError('Expected a public GitHub release URL')
    opener = urllib.request.build_opener(ReleaseRedirect())
    with opener.open(url, timeout=120) as response, archive.open('xb') as output:
        while block := response.read(1024 * 1024):
            limit -= len(block)
            if limit < 0:
                raise ValueError('Download exceeds dependency size limit')
            output.write(block)


def extract(archive, destination, expected):
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        names = [item.filename for item in entries]
        if len(names) != len(set(names)) or set(names) != set(expected):
            raise ValueError('Dependency archive must match the committed file manifest')
        if sum(item.file_size for item in entries) > 2_000_000_000:
            raise ValueError('Unexpected dependency bundle size')
        for item in entries:
            path = Path(item.filename)
            if (not path.parts or path.anchor or '..' in path.parts or ':' in item.filename
                    or '\\' in item.orig_filename or path.as_posix() != item.orig_filename
                    or any(p.endswith(('.', ' ')) or PureWindowsPath(p).is_reserved() for p in path.parts)):
                raise ValueError('Unsafe archive path')
            if stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError('Archive symlinks are forbidden')
            output = destination / path
            output.parent.mkdir(parents=True, exist_ok=True)
            with source.open(item) as src, output.open('xb') as dst:
                while block := src.read(1024 * 1024):
                    dst.write(block)
            if sha256(output) != expected[item.filename]:
                raise ValueError(f'Dependency checksum mismatch: {item.filename}')
    verify_tree(destination, expected)


def main():
    parser = argparse.ArgumentParser()
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument('--archive', type=Path)
    origin.add_argument('--url')
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--output', type=Path, default=SOURCE / '.deps/release-inputs')
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError('Choose a new directory for dependency extraction')
    lock = json.loads((SOURCE / 'packaging/third-party.lock.json').read_text(encoding='utf-8'))
    with tempfile.TemporaryDirectory() as temp:
        archive = args.archive
        if not re.fullmatch(r'[0-9a-fA-F]{64}', args.sha256):
            raise ValueError('Invalid dependency checksum')
        if args.url is not None:
            archive = Path(temp) / 'inputs.zip'
            download(args.url, archive, 2_000_000_000)
        if sha256(archive) != args.sha256.lower():
            raise ValueError('Dependency bundle SHA-256 mismatch')
        extract(archive, args.output, lock['files'])
    print('Dependency source and notice bundle verified.')


if __name__ == '__main__':
    main()
