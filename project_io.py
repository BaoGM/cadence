# SPDX-License-Identifier: GPL-3.0-only
import json
import os
import tempfile
from pathlib import Path


PROJECT_BYTES = 64 * 1024 * 1024
SETTINGS_BYTES = 4 * 1024 * 1024


class ProjectSizeError(ValueError):
    pass


def read_json(path, size_limit, error):
    with Path(path).open('rb') as stream:
        file_size = os.fstat(stream.fileno()).st_size
        if file_size > size_limit:
            raise ValueError(error)
        data = stream.read(file_size + 1)
        if len(data) > file_size:
            raise ValueError(error)
    try:
        return json.loads(data.decode('utf-8'))
    except RecursionError:
        raise ValueError('Fichier JSON invalide.') from None


def read_object(path, limit=SETTINGS_BYTES, error='Fichier trop volumineux.'):
    data = read_json(path, limit, error)
    if not isinstance(data, dict):
        raise ValueError('Fichier JSON invalide.')
    return data


def compact_json_chunks(data):
    # iterencode produces tiny tokens. Aggregate them without buffering a whole project.
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(',', ':'))
    pieces = []
    size = 0
    for token in encoder.iterencode(data):
        size += len(token)
        if size >= 65536:
            if pieces:
                yield ''.join(pieces)
                pieces.clear()
            yield token
            size = 0
        else:
            pieces.append(token)
    if pieces:
        yield ''.join(pieces)


def write_project(path, data):
    write_json_chunks(path, compact_json_chunks(data), PROJECT_BYTES, 'Fichier de projet trop volumineux.')


def write_json_chunks(path, chunks, size_limit, error, *, durable=False):
    target = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            size = 0
            for chunk in chunks:
                if len(chunk) > size_limit - size:
                    raise ProjectSizeError(error)
                for start in range(0, len(chunk), 262144):
                    encoded = chunk[start:start + 262144].encode('utf-8')
                    size += len(encoded)
                    if size > size_limit:
                        raise ProjectSizeError(error)
                    stream.write(encoded)
            if durable:
                stream.flush()
                os.fsync(stream.fileno())
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
