# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path
import json

from model import Document
import playlist_store as lib
from test_drawing import application, window


def test_playlist_dates_preserve_manual_order(tmp_path, monkeypatch):
    stamps = iter(range(100, 200))
    monkeypatch.setattr(lib, 'timestamp', lambda: next(stamps))
    store = lib.PlaylistStore(tmp_path/'playlists.json')
    z, a, b = [str(tmp_path/name) for name in ('Z.mp4', 'À.mp4', 'b.mp4')]
    key = store.create('Rushes', [z])
    store.set_files(key, [z, a])
    store.set_files(key, [b, a, z])
    store.opened(key, None, [b])
    store.opened(key, None, [z])
    expected = [
        ('name', False, [a,b,z]), ('name', True, [z,b,a]),
        ('added', True, [b,a,z]), ('added', False, [z,a,b]),
        ('opened', True, [z,b,a]), ('opened', False, [b,z,a]),
        ('manual', False, [b,a,z])]
    for mode, reverse, order in expected:
        store.set_sort(mode, reverse)
        store = lib.PlaylistStore(store.path)
        assert store.display_files(key) == order
        assert store.files(key) == [b,a,z]
    store.set_files(key, [a, b])
    store.set_files(key, [a, b, z])
    store.set_sort('opened', True)
    assert store.display_files(key) == [b,a,z]


def test_legacy_library_unknown_dates_last(tmp_path):
    a,b,c = [str(tmp_path/name) for name in ('a.mov','b.mov','c.mov')]
    path = tmp_path/'saved.json'
    path.write_text(json.dumps(dict(format='cadence-playlists', version=1, entries=[
        dict(name='Legacy', id='old', kind='list', files=[b,a])])))
    store = lib.PlaylistStore(path)
    store.set_files('old', [b,a,c])
    store.set_sort('added')
    assert store.display_files('old') == [c,b,a]
    store.opened('old', None, [a])
    store.set_sort('opened')
    assert store.display_files('old') == [a,b,c]
    assert store.files('old') == [b,a,c]


def test_followed_folder_refresh_respects_dates(tmp_path):
    store = lib.PlaylistStore(tmp_path/'saved.json')
    key = store.create('Watched', root=tmp_path)
    a,b = [str(tmp_path/name) for name in ('a.mov','b.mov')]
    child = str(tmp_path/'child')
    store.scanned(key, tmp_path, [b,a], directories=[child])
    store.opened(key, tmp_path, [a])
    store.scanned(key, tmp_path, [a,b], refresh=True, directories=[child])
    store.set_sort('opened', True)
    assert store.display_files(key) == [a,b]
    assert store.files(key) == [b,a]
    assert store.entry(key)['folders'][child]['added']


def test_sorted_library_preserves_selection_and_open_order(window, tmp_path, monkeypatch):
    panel = window.playlists_panel
    store = panel.store
    z,a,b = [str(tmp_path/name) for name in ('Z.mp4','A.mp4','B.mp4')]
    for path in (a,b,z): Path(path).touch()
    key = store.create('Zulu', [b,z,a])
    other = store.create('Alpha', [a])
    panel.rebuild((key, None))
    group = panel.tree.topLevelItem(1)
    panel.files.setCurrentRow(0)
    panel.apply_sort('name', tree=True)
    panel.apply_sort('name')
    assert panel.all_paths() == [a,b,z]
    assert panel.selected_paths() == [b]
    assert panel.current == (key, None)
    assert group.child(0).text(0) == 'Alpha'
    panel.remove_files()
    assert store.files(key) == [z,a]
    assert Path(b).exists()
    attempts = []
    monkeypatch.setattr(window, 'begin_media_open', lambda paths,title,prepare,success,error: attempts.append((paths,success)))
    panel.open_current()
    assert attempts[0][0] == [a,z]
    assert not store.entry(key).get('opened')
    panel.tree.setCurrentItem(group.child(0))
    attempts[0][1](Document())
    assert store.entry(key)['opened'] and not store.entry(other).get('opened')
    panel.apply_sort('opened', True, tree=True)
    panel.apply_sort('opened', True)
    assert group.child(0).text(0) == 'Zulu'
    assert panel.current == (other, None)
    panel.tree.setCurrentItem(group.child(0))
    panel.apply_sort('manual', tree=True)
    panel.apply_sort('manual')
    assert panel.all_paths() == [z,a]
    assert panel.files.acceptDrops()
    assert not window.job
