# SPDX-License-Identifier: GPL-3.0-only
import copy
import os
import stat
from pathlib import Path
import uuid
import time
import unicodedata

from preferences import preference_path
from project_io import compact_json_chunks, read_object, write_json_chunks


VIDEO_EXTENSIONS = {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.mpg', '.mpeg', '.mts', '.m2ts', '.wmv', '.gif'}
LIBRARY_BYTES = 16 * 1024 * 1024
LIBRARY_LIMIT_ERROR = 'Bibliothèque de listes trop volumineuse.'
MAX_ENTRIES = 10000
FAVORITES_ID = 'video-favorites'


def canonical(path):
    return str(Path(path).expanduser().resolve())


def path_key(path):
    return os.path.normcase(os.path.abspath(path))


def unique_paths(paths):
    result, seen = [], set()
    for value in paths:
        path = canonical(value); key = path_key(path)
        if key not in seen:
            seen.add(key); result.append(path)
    return result


SORT_MODES = ('manual', 'name', 'added', 'opened')


def timestamp():
    return time.time_ns() // 1_000_000


def valid_date(value):
    return value if type(value) is int and 0 < value < 253402300800000 else 0


def file_dates(record):
    # Dates follow the stored manual order, so large libraries need no second copy of each path.
    dates = record.get('file_dates')
    if not isinstance(dates, list) or len(dates) != len(record['files']):
        return [[0, 0] for _ in record['files']]
    return [[valid_date(row[0]), valid_date(row[1])] if isinstance(row, list) and len(row) == 2
            else [0, 0] for row in dates]


def replace_files(record, paths, now):
    previous = {path_key(p): pair for p, pair in zip(record['files'], file_dates(record))}
    record['file_dates'] = [previous.get(path_key(p), [now, 0]) for p in paths]
    record['files'] = paths


def name_key(name):
    return ''.join(c for c in unicodedata.normalize('NFD', name.casefold()) if not unicodedata.combining(c))


def scan_folder(path,*,skip_junctions=False):
    directories, files = [], []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                if skip_junctions and os.name=='nt' and entry.stat(follow_symlinks=False).st_reparse_tag==stat.IO_REPARSE_TAG_MOUNT_POINT:
                    continue
                directories.append(canonical(entry.path))
            elif entry.is_file() and Path(entry.name).suffix.lower() in VIDEO_EXTENSIONS: files.append(canonical(entry.path))
    return sorted(directories, key=str.casefold), sorted(files, key=str.casefold)


def has_subfolders(path, excluded=()):
    hidden={path_key(folder) for folder in excluded}
    try:
        with os.scandir(path) as entries:
            return any(entry.is_dir(follow_symlinks=False) and path_key(entry.path) not in hidden for entry in entries)
    except OSError:
        return False


def ordered_folder_files(record, files):
    excluded={path_key(path) for path in record.get('excluded',())}
    available={path_key(path):path for path in files if path_key(path) not in excluded}
    ordered=[available.pop(path_key(path)) for path in record.get('files',()) if path_key(path) in available]
    return ordered+list(available.values())


def folder_tree_files(folder, records, cancel):
    from media import Cancelled
    root=Path(canonical(folder))
    pending=[str(root)]; result=[]; visited=set()
    while pending:
        if cancel.is_set(): raise Cancelled()
        directory=pending.pop()
        key=path_key(directory)
        if key in visited or not Path(directory).is_relative_to(root): continue
        visited.add(key)
        children,files=scan_folder(directory,skip_junctions=True)
        record=records.get(directory,{})
        result.extend(ordered_folder_files(record,files))
        hidden={path_key(path) for path in record.get('excluded_folders',())}
        pending.extend(child for child in reversed(children) if path_key(child) not in hidden)
    return result


class PlaylistStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else preference_path().with_name('playlists.json')
        self.entries = []
        self.file_order = self.tree_order = ('manual', False)
        if self.path.exists():
            data = read_object(self.path, LIBRARY_BYTES, LIBRARY_LIMIT_ERROR)
            if data.get('format') != 'cadence-playlists' or data.get('version') != 1:
                raise ValueError('Bibliothèque de listes incompatible.')
            entries = data.get('entries')
            if not isinstance(entries, list) or len(entries) > MAX_ENTRIES: raise ValueError('Bibliothèque de listes invalide.')
            ids = set()
            for item in entries:
                if not isinstance(item, dict) or item.get('kind') not in ('folder', 'list'):
                    raise ValueError('Liste de lecture invalide.')
                if any(not isinstance(item.get(k), str) or not item[k] for k in ('id', 'name')) or item['id'] in ids:
                    raise ValueError('Liste de lecture invalide.')
                if item['id'] == FAVORITES_ID and (item['kind'] != 'list' or item.get('root')):
                    raise ValueError('Liste de lecture invalide.')
                ids.add(item['id'])
                if item['kind'] == 'list': self.validate_paths(item.get('files'))
                else:
                    if not isinstance(item.get('root'), str) or not isinstance(item.get('folders'), dict):
                        raise ValueError('Dossier suivi invalide.')
                    for folder, record in item['folders'].items():
                        if not Path(folder).is_absolute() or not isinstance(record, dict): raise ValueError('Dossier suivi invalide.')
                        self.validate_paths(record.get('files')); self.validate_paths(record.get('excluded'))
                        self.validate_paths(record.get('excluded_folders',[]))
            self.entries = entries
            # 2.0.44 used one sort for both views. Keep its fields for the file order.
            if data.get('sort_mode') in SORT_MODES:
                self.file_order = data['sort_mode'], data['sort_mode'] != 'manual' and data.get('descending') is True
            if data.get('tree_sort_mode') in SORT_MODES:
                self.tree_order = data['tree_sort_mode'], data['tree_sort_mode'] != 'manual' and data.get('tree_descending') is True
            else:
                self.tree_order = self.file_order

    @staticmethod
    def validate_paths(values):
        if not isinstance(values, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in values):
            raise ValueError('Chemins de vidéos invalides.')

    def commit(self, entries, *, file_order=None, tree_order=None):
        if len(entries) > MAX_ENTRIES:
            raise ValueError(LIBRARY_LIMIT_ERROR)
        file_order = file_order or self.file_order
        tree_order = tree_order or self.tree_order
        payload = dict(format='cadence-playlists', version=1, entries=entries,
                       sort_mode=file_order[0], descending=file_order[1],
                       tree_sort_mode=tree_order[0], tree_descending=tree_order[1])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_json_chunks(self.path, compact_json_chunks(payload), LIBRARY_BYTES, LIBRARY_LIMIT_ERROR)
        self.entries = entries
        self.file_order, self.tree_order = file_order, tree_order

    def set_sort(self, mode, descending=False, *, tree=False):
        if mode not in SORT_MODES: raise ValueError(mode)
        order = mode, mode != 'manual' and bool(descending)
        if tree: self.commit(self.entries, tree_order=order)
        else: self.commit(self.entries, file_order=order)

    @staticmethod
    def ordered(rows, label, date, order):
        mode, descending = order
        if mode == 'manual':
            return rows
        if mode == 'name':
            return sorted(rows, key=lambda row: name_key(label(row)), reverse=descending)
        # Unknown legacy dates and items never opened always follow the dated rows.
        def key(row):
            stamp = valid_date(date(row, mode))
            return not stamp, -stamp if descending else stamp
        return sorted(rows, key=key)

    def entry(self, identity):
        return next(item for item in self.entries if item['id'] == identity)

    def create(self, name, paths=(), root=None):
        entry = dict(id=uuid.uuid4().hex, name=name.strip() or 'Liste', kind='folder' if root else 'list')
        entry['added'] = timestamp()
        if root: entry.update(root=canonical(root), folders={})
        else:
            entry['files'] = unique_paths(paths)
            entry['file_dates'] = [[entry['added'], 0] for _ in entry['files']]
        self.commit(self.entries + [entry])
        return entry['id']

    def update(self, identity, operation):
        previous = self.entry(identity)
        updated = copy.deepcopy(previous)
        operation(updated)
        self.commit([updated if item is previous else item for item in self.entries])

    def folder_name(self, identity, folder):
        item = self.entry(identity)
        if path_key(folder) == path_key(item['root']): return item['name']
        return item.get('folder_names', {}).get(canonical(folder), Path(folder).name)

    def rename(self, identity, name, folder=None):
        if not name.strip(): return
        def operation(item):
            if folder and path_key(folder) != path_key(item['root']):
                item.setdefault('folder_names', {})[canonical(folder)] = name.strip()
            else: item['name'] = name.strip()
        self.update(identity, operation)

    def remove(self, identity):
        self.commit([item for item in self.entries if item['id'] != identity])

    def remove_nodes(self,nodes):
        folders={}
        for identity,folder in nodes:
            folders.setdefault(identity,[]).append(folder)
        remaining=[]
        for entry in self.entries:
            selected=folders.get(entry['id'],())
            if any(not folder or path_key(folder)==path_key(entry['root']) for folder in selected):
                continue
            if selected:
                entry=copy.deepcopy(entry)
            for folder in selected:
                parent=canonical(Path(folder).parent)
                record=entry['folders'].setdefault(parent,dict(files=[],excluded=[]))
                record['excluded_folders']=unique_paths([*record.get('excluded_folders',()),folder])
            remaining.append(entry)
        self.commit(remaining)

    def files(self, identity, folder=None):
        item = self.entry(identity)
        if item['kind'] == 'list': return list(item['files'])
        return list(item['folders'].get(canonical(folder or item['root']), {}).get('files', []))

    def display_files(self, identity, folder=None):
        entry = self.entry(identity)
        record = entry if entry['kind'] == 'list' else entry['folders'].get(canonical(folder or entry['root']), {})
        paths = record.get('files', [])
        if not paths or self.file_order[0] == 'manual':
            return list(paths)
        dates = file_dates(record) if self.file_order[0] != 'name' else []
        indices = self.ordered(range(len(paths)), lambda i: Path(paths[i]).name,
                               lambda i, mode: dates[i][0 if mode == 'added' else 1], self.file_order)
        return [paths[i] for i in indices]

    def opened(self, identity, folder, paths):
        keys = {path_key(p) for p in paths}
        now = timestamp()
        def mark(entry):
            record = entry if entry['kind'] == 'list' else entry['folders'][canonical(folder or entry['root'])]
            dates = file_dates(record)
            for path, pair in zip(record['files'], dates):
                if path_key(path) in keys: pair[1] = now
            record['file_dates'] = dates
            record['opened'] = entry['opened'] = now
        self.update(identity, mark)

    def scanned(self, identity, folder, files, refresh=False, *, directories=()):
        folder = canonical(folder)
        def operation(item):
            previous = item['folders'].get(folder, dict(files=[], excluded=[]))
            excluded = [] if refresh else previous['excluded']
            ordered = ordered_folder_files(dict(files=previous['files'],excluded=excluded),files)
            now = timestamp()
            replace_files(previous, ordered, now)
            previous.update(excluded=excluded, excluded_folders=[] if refresh else previous.get('excluded_folders',[]))
            item['folders'][folder] = previous
            hidden = {path_key(p) for p in previous['excluded_folders']}
            for directory in directories:
                if path_key(directory) not in hidden:
                    item['folders'].setdefault(directory, dict(files=[], excluded=[], added=now))
        self.update(identity, operation)

    def favorites(self):
        return next((entry for entry in self.entries if entry['id'] == FAVORITES_ID), None)

    def set_favorites(self, paths, enabled):
        # Keep the original media paths, including temporarily offline sources.
        entry = self.favorites()
        current = entry['files'] if entry else []
        files = {path_key(p): p for p in current}
        for path in paths:
            key = path_key(path)
            if enabled:
                files.setdefault(key, os.path.abspath(path))
            else:
                files.pop(key, None)
        updated = list(files.values())
        if current == updated:
            return False
        now = timestamp()
        if entry:
            record = entry.copy()
            replace_files(record, updated, now)
            self.commit([record if item is entry else item for item in self.entries])
        else:
            record = dict(id=FAVORITES_ID, name='Vidéos favorites', kind='list', added=now, files=[])
            replace_files(record, updated, now)
            self.commit(self.entries + [record])
        return True

    def set_files(self, identity, paths, folder=None, removed=()):
        paths = unique_paths(paths)
        def operation(item):
            if item['kind'] == 'list': replace_files(item, paths, timestamp())
            else:
                record = item['folders'].setdefault(canonical(folder or item['root']), dict(files=[], excluded=[]))
                replace_files(record, paths, timestamp())
                keys = {path_key(p) for p in paths}
                record['excluded'] = [p for p in unique_paths(record['excluded'] + list(removed))
                                      if path_key(p) not in keys]
        self.update(identity, operation)


def copy_into_folder(paths, folder, progress, cancel):
    from media import Cancelled
    root = Path(folder); copied, result = [], []
    try:
        for index, value in enumerate(paths):
            source = Path(value)
            if cancel.is_set(): raise Cancelled()
            if path_key(source.parent) == path_key(root):
                result.append(canonical(source)); continue
            suffix = 1
            while True:
                target = root / (source.name if suffix == 1 else f'{source.stem} ({suffix}){source.suffix}')
                try: output = target.open('xb'); break
                except FileExistsError: suffix += 1
            copied.append(target)
            total, done = max(1, source.stat().st_size), 0
            with output, source.open('rb') as input_file:
                while block := input_file.read(4 * 1024 * 1024):
                    if cancel.is_set(): raise Cancelled()
                    output.write(block); done += len(block)
                    progress((index + done / total) / len(paths), 'Copie des vidéos')
            result.append(canonical(target))
        return result
    except BaseException:
        for target in copied: target.unlink(missing_ok=True)
        raise
