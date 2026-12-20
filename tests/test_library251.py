# SPDX-License-Identifier: GPL-3.0-only
import json
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt

import playlist_store as lib
from library_style import POSTER_ROLE, media_details
from test_drawing import application, window
from test_references1100 import media
import ui_text


def test_large_playlist_utf8_limit_and_failed_updates(tmp_path, monkeypatch):
    store = lib.PlaylistStore(tmp_path / 'lists.json')
    paths = [str(tmp_path / f'Séquence n°{i} 🎬.mp4') for i in range(401)]
    store.set_favorites(paths, True)
    key = store.create('Rushes', [paths[0]])
    saved = store.path.read_bytes()
    assert saved == json.dumps(json.loads(saved), ensure_ascii=False, separators=(',', ':')).encode()
    monkeypatch.setattr(lib, 'LIBRARY_BYTES', len(saved))
    store.set_sort('manual')
    assert store.path.read_bytes() == saved
    with pytest.raises(ValueError):
        store.opened(key, None, [paths[0]])
    with pytest.raises(ValueError):
        store.set_favorites([paths[0] + '.mov'], True)
    assert store.path.read_bytes() == saved
    assert store.entries == lib.PlaylistStore(store.path).entries
    assert list(tmp_path.iterdir()) == [store.path]


def test_exclusion_rollback_isolated_to_followed_folder(tmp_path, monkeypatch):
    store = lib.PlaylistStore(tmp_path / 'lists.json')
    child = tmp_path / 'subfolder'
    child.mkdir()
    watched = store.create('Folder', root=tmp_path)
    other = store.create('Keep this list', [tmp_path/'a.mov'])
    store.scanned(watched, tmp_path, [], directories=[str(child)])
    saved = store.path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(lib, 'LIBRARY_BYTES', 1)
        with pytest.raises(ValueError):
            store.remove_nodes([(watched, str(child))])
    assert store.path.read_bytes() == saved
    assert store.entries == lib.PlaylistStore(store.path).entries
    store.remove_nodes([(watched, str(child))])
    assert store.entry(watched)['folders'][str(tmp_path)]['excluded_folders'] == [str(child)]
    assert store.files(other) == [str(tmp_path/'a.mov')]


def test_reference_poster_tracks_duplicates_and_refresh(window):
    w = window
    w.reference_sources = {key: media(key) for key in 'zab'}
    w.reference_order = list('zaba')
    w.rebuild_reference_index()
    w.reference_sort.set_order('name', True)
    frame = np.zeros((90,160,3), np.uint8)
    w.remember_thumbnail('a', frame)
    def posters():
        return sorted(item.data(Qt.UserRole) for row in range(w.reference_list.count())
                      if (item := w.reference_list.item(row)).data(POSTER_ROLE))
    assert posters() == [1,3]
    w.reference_order = list('bza')
    w.rebuild_reference_index()
    assert posters() == [2]
    w.remember_thumbnail('b', frame)
    assert posters() == [0,2]
    w.reference_order = ['z']
    w.rebuild_reference_index()
    w.remember_thumbnail('a',frame)
    assert posters() == []
    w.remember_thumbnail('z',frame)
    assert posters() == [0]


def test_rate_and_duration_follow_data_and_language(application):
    before = ui_text.language()
    try:
        for language in ('fr', 'en', 'fr'):
            ui_text.set_language(language)
            for frames, rate, shown in ((120,'24','24'),(7201,'24000/1001','23.976')):
                details = media_details(dict(frames=frames, fps=rate, width=1280, height=720))
                duration = '0:05' if frames == 120 else '5:00'
                assert details == f"1280 × 720 · {shown} {ui_text.tr('i/s')} · {duration}"
                assert media_details(dict(frames=frames, fps=rate, has_video=False)) == duration
            assert media_details(dict(fps=0)) == ''
    finally:
        ui_text.set_language(before)


def test_sort_revalidates_missing_state_and_selection(window, tmp_path):
    panel = window.playlists_panel
    a,b = tmp_path/'é.mov', tmp_path/'b.mp4'
    a.touch()
    key = panel.store.create('Plans', [a,b])
    panel.rebuild((key, None))
    panel.files.setCurrentRow(0)
    missing = ui_text.tr('Introuvable')
    assert [panel.files.item(i).text() for i in range(2)] == [a.name, b.name+' — '+missing]
    b.touch()
    a.rename(tmp_path/'elsewhere.mov')
    panel.apply_sort('name')
    assert [panel.files.item(i).text() for i in range(2)] == [b.name, a.name+' — '+missing]
    assert panel.selected_paths() == [str(a)]


def test_incremental_listing_matches_rebuild_and_clears_obsolete_roles(window):
    from dataclasses import replace
    from fractions import Fraction
    from library_style import (TITLE_ROLE, DETAIL_ROLE, MEDIA_ROLE, PREVIEW_ROLE, SYMBOL_ROLE,
                               VIDEO_PATH_ROLE)
    from model import Segment, State

    w = window
    w.doc.media = {key:dict(id=key, name=name, path=name, fps=24, width=160, height=90,
                            frames=30, has_video=key!='s')
                   for key,name in [('a','A.mp4'),('b','B.mp4'),('s','Audio.flac')]}
    w.doc.fps = Fraction(24000,1001)
    roles = (Qt.DisplayRole, Qt.ToolTipRole, Qt.UserRole, MEDIA_ROLE, TITLE_ROLE, DETAIL_ROLE,
             PREVIEW_ROLE, VIDEO_PATH_ROLE, SYMBOL_ROLE)

    def contents(view):
        return [tuple(view.item(i).data(role) for role in roles) for i in range(view.count())]

    def compare(state):
        w.doc.state = state
        w.refresh_library()
        before = contents(w.playlist), contents(w.media_list)
        w.library_signature = None
        w.refresh_library()
        assert before == (contents(w.playlist), contents(w.media_list))

    video = tuple(Segment(key, 0, 3) for key in 'ab' * 12)
    initial = State(video)
    compare(initial)
    first, source = w.playlist.item(0), w.media_list.item(0)
    w.doc.state = replace(initial, exposure=1.)
    w.refresh_library()
    assert w.playlist.item(0) is first and w.media_list.item(0) is source
    assert w.playlist.item(0).data(VIDEO_PATH_ROLE) == 'A.mp4'
    w.playlist.item(0).setSelected(True)
    sound = (Segment('s',0,3),) * 25
    gaps = (Segment(None,0,3),) * 24
    w.doc.state = State(gaps, audio_segments=sound)
    w.refresh_library()
    assert not w.playlist.selectedItems()
    assert w.playlist.count() == 25
    assert w.playlist.item(24).data(Qt.UserRole) == (72,75)
    for i in (0, 23, 24):
        row = w.playlist.item(i)
        assert row.data(MEDIA_ROLE) == 's' and row.data(SYMBOL_ROLE) == 'wave'
        assert row.data(PREVIEW_ROLE) is None and row.data(VIDEO_PATH_ROLE) is None
    compare(initial)
    compare(State(video[:9]+(replace(video[9],reversed=True),)+video[10:]))
    assert w.playlist.item(9).data(PREVIEW_ROLE)[4] == 2
    compare(State(video[:3]+gaps[3:8], audio_segments=sound[:5]))
    assert w.playlist.item(7).data(MEDIA_ROLE) is None
    compare(State((Segment('a',0,1),)))
    compare(State())


def test_compact_json_preserves_utf8_and_rejects_oversize_atomically(tmp_path):
    import project_io
    data = {'items':['première 🎞', 'Vérification'] * 7300, 'long':'🔈' * 66000}
    chunks = list(project_io.compact_json_chunks(data))
    raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    assert len(chunks) > 2 and ''.join(chunks).encode('utf-8') == raw
    path = tmp_path / 'test.cadence'
    path.write_bytes(b'old')
    with pytest.raises(project_io.ProjectSizeError):
        project_io.write_json_chunks(path, iter(chunks), len(raw)-1, 'limit')
    assert path.read_bytes() == b'old' and list(tmp_path.iterdir()) == [path]
    project_io.write_json_chunks(path, iter(chunks), len(raw), 'limit')
    assert path.read_bytes() == raw
