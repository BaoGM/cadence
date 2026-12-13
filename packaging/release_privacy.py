# SPDX-License-Identifier: GPL-3.0-only
"""Offline release checks. Never include matching bytes in error messages."""
from pathlib import Path, PurePosixPath, PureWindowsPath
import io
import re
import zipfile


PRIVATE = re.compile(
    r'(?i)(?:\.env(?:\..*)?|\.git|\.git-credentials|\.aws|\.ssh|\.gnupg|[._]netrc|\.npmrc|\.pypirc|'
    r'id_(?:rsa|dsa|ecdsa|ed25519)|credentials(?:\..*)?|secrets\.(?:json|ya?ml)|'
    r'.*\.(?:key|pfx|p12|jks|kdbx|keystore|rdp|ovpn|dmp))'
)
PROFILE = re.compile(rb'(?i)(?:[a-z]:/+users|/home|/users)/+([^/\x00-\x1f<>:"|?*]{1,128})/')
# Generic accounts found in upstream CPython, Qt and FFmpeg build metadata.
BUILD_USERS = {b'administrator', b'qt', b'buildd', b'runner', b'test', b'runneradmin', b'packer', b'linuxbrew'}
VENDOR_LOGS = {'FFmpeg-export/builder/' + name + '.log' for name in ('ffmpeg', 'shader', 'static-provenance')}
KEY = re.compile(
    rb'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----\s+[A-Za-z0-9+/=]{16,}'
    rb'|github_pat_[A-Za-z0-9_]{50,}|gh[pousr]_[A-Za-z0-9]{30,}|(?:AKIA|ASIA)[A-Z0-9]{16}'
    rb'|sk-(?:(?:proj-|svcacct-|ant-)[A-Za-z0-9_-]{28,}|[a-zA-Z0-9]{32,})|AIza[A-Za-z0-9_-]{35}'
    rb'|sk_live_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{18,}'
)
SENSITIVE = re.compile(
    rb'''(?i)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd|application[_-]?secret|consumer[_-]?key)["']?\s*[:=]\s*["'][a-z0-9_+./=-]{12,}["']'''
    rb'|(?:https?|s?ftp|ssh)://[a-z0-9._-]+:[a-z0-9_+.%!$=-]{6,}@'
    rb'|[?&](?:x-amz-signature|access_token|api_key|sig)=[a-z0-9%+/_=-]{12,}'
)
BLOCK = 1024 * 1024
KEY_START = re.compile(rb'-----BEGIN |github_pat_|gh[pousr]_|AKIA|ASIA|sk-|AIza|sk_live_|xox')
FIELD_START = re.compile(rb'api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|passw|application[_-]?secret|consumer[_-]?key|https?://|s?ftp://|ssh://|[?&](?:x-amz-signature|access_token|api_key|sig)=')


def check_name(name):
    relative = PurePosixPath(name)
    if (not relative.parts or relative.is_absolute() or relative.as_posix() != name
            or re.search(r'[\\:<>"|?*\x00-\x1f]', name)
            or any(p.endswith(('.', ' ')) or PureWindowsPath(p).is_reserved()
                   or PRIVATE.fullmatch(p) for p in relative.parts)):
        raise ValueError('Unsafe path or private file in distribution')
    if relative.suffix.lower() == '.log' and relative.as_posix() not in VENDOR_LOGS:
        raise ValueError('Unexpected log in distribution')


def check_stream(stream, name):
    # Overlap catches strings split across blocks, including UTF-16LE debug strings.
    tail = b''
    while block := stream.read(BLOCK):
        data = tail + block
        tail = data[-4096:]
        flat = data.replace(b'\x00', b'').replace(b'\\', b'/')
        lower = flat.lower()
        if (b'/users/' in lower
                or b'/home/' in lower):
            for match in PROFILE.finditer(flat):
                user = match[1].strip().lower()
                if user not in BUILD_USERS or user == Path.home().name.lower().encode():
                    raise ValueError(f'Personal build path in {name}')
        for marker in KEY_START.finditer(flat):
            pos = marker.start()
            if marker[0] == b'sk-' and pos and flat[pos-1:pos].isalnum():
                continue
            token = KEY.match(flat, pos)
            if token:
                # Null-separated symbol names must not form a synthetic access key.
                value = token[0]
                if value not in data and b'\0'.join(value[i:i+1] for i in range(len(value))) not in data:
                    continue
                raise ValueError(f'Possible secret in {name}')
        if any(SENSITIVE.match(flat, marker.start()) for marker in FIELD_START.finditer(lower)):
            raise ValueError(f'Possible secret in {name}')


def check_file(path, name):
    check_name(name)
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ValueError('Missing or linked release file')
    with path.open('rb') as source:
        check_stream(source, name)


def check_zip(package, *, nested=True):
    with zipfile.ZipFile(package) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > 25_000 or sum(i.file_size for i in entries) > 2_000_000_000:
            raise ValueError('Unexpected release archive size')
        seen = set()
        for item in entries:
            name = item.orig_filename.removesuffix('/')
            check_name(name)
            if name.casefold() in seen:
                raise ValueError('Duplicate ZIP member')
            seen.add(name.casefold())
            if item.external_attr >> 28 == 0xA:
                raise ValueError('Linked ZIP member')
            if item.is_dir():
                if item.file_size:
                    raise ValueError('Unexpected ZIP directory contents')
                continue
            with archive.open(item) as stream:
                if PurePosixPath(name).name.casefold() == 'cadence-sources.zip':
                    if not nested or item.file_size > 128 * 1024**2:
                        raise ValueError('Unexpected source archive size')
                    check_zip(io.BytesIO(stream.read()), nested=False)
                else:
                    check_stream(stream, item.filename)
