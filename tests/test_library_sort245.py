# SPDX-License-Identifier: GPL-3.0-only
import json

import pytest

from playlist_store import PlaylistStore
from test_drawing import application, window


def test_upgrade_shared_sort_and_keep_saved_orders(tmp_path, monkeypatch):
    file = tmp_path / 'playlists.json'
    data = dict(format='cadence-playlists', version=1, sort_mode='opened', descending=True,
                entries=[dict(id='saved', name='Plan', kind='list', added=10, opened=20,
                              files=[str(tmp_path/'a.mov')], file_dates=[[12, 20]])])
    file.write_text(json.dumps(data))
    store = PlaylistStore(file)
    assert store.tree_order == store.file_order == ('opened', True)
    assert json.loads(file.read_text()) == data
    store.set_sort('name', tree=True)
    store = PlaylistStore(file)
    assert store.tree_order == ('name', False)
    assert store.file_order == ('opened', True)
    store.set_sort('added', True)
    store = PlaylistStore(file)
    assert store.tree_order == ('name', False)
    assert store.file_order == ('added', True)
    assert store.entries == data['entries']
    monkeypatch.setattr('playlist_store.LIBRARY_BYTES', 1)
    with pytest.raises(ValueError):
        store.set_sort('manual', tree=True)
    assert store.tree_order == ('name', False)
    assert store.file_order == ('added', True)


def test_sort_buttons_are_independent(window, tmp_path, monkeypatch):
    panel = window.playlists_panel
    store = panel.store
    z, a = [str(tmp_path / name) for name in ('Z.mp4', 'A.mp4')]
    key = store.create('Zulu', [z, a])
    store.create('Alpha', [])
    panel.rebuild((key, None))
    group = panel.tree.topLevelItem(1)
    panel.files.setCurrentRow(0)
    answers = iter([('name', False), ('name', False), ('manual', False), ('manual', False)])
    monkeypatch.setattr('playlist_ui.choose_sort_order', lambda *args: next(answers))
    panel.tree_sort_button.click()
    assert group.child(0).text(0) == 'Alpha'
    assert panel.files.acceptDrops() and panel.all_paths() == [z,a]
    panel.file_sort_button.click()
    assert panel.all_paths() == [a,z] and not panel.files.acceptDrops()
    assert panel.selected_paths() == [z]
    panel.tree_sort_button.click()
    assert group.child(0).text(0) == 'Zulu'
    assert panel.all_paths() == [a,z] and not panel.files.acceptDrops()
    panel.file_sort_button.click()
    assert panel.all_paths() == [z,a] and panel.files.acceptDrops()
    assert panel.selected_paths() == [z]
    assert panel.current == (key, None) and store.files(key) == [z,a]


def test_last_opened_only_reorders_requested_view(window, tmp_path, monkeypatch):
    stamps = iter(range(100, 200))
    monkeypatch.setattr('playlist_store.timestamp', lambda: next(stamps))
    panel = window.playlists_panel
    store = panel.store
    a, b = [str(tmp_path / name) for name in ('A.mp4', 'B.mp4')]
    first = store.create('A', [a,b])
    second = store.create('B', [b,a])
    panel.rebuild((second, None))
    group = panel.tree.topLevelItem(1)
    panel.apply_sort('opened', True, tree=True)
    panel.record_opened((second, None), [a])
    assert group.child(0).text(0) == 'B'
    assert panel.all_paths() == [b,a]
    panel.apply_sort('manual', tree=True)
    panel.apply_sort('opened', True)
    assert panel.all_paths() == [a,b]
    panel.record_opened((second, None), [b])
    assert group.child(0).text(0) == 'A'
    assert panel.all_paths() == [b,a]
    assert store.files(first) == [a,b]
