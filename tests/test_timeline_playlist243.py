# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from model import Document
from playlist_store import PlaylistStore, canonical
from test_drawing import application, window
from test_render1170 import clips
from test_timeline200 import move_pointer, point
from test_timeline_library204 import wait_for


@pytest.mark.parametrize('simple,action', [
    (False, 'append'), (True, 'empty'), (False, 'release_alt'), (False, 'watched'),
    (True, 'range'), (False, 'escape'), (True, 'selected'),
])
def test_alt_drag_clip_to_playlist(window, application, clips, tmp_path, simple, action):
    doc = Document()
    doc.append_media(clips)
    if action == 'range':
        doc.select(4, doc.state.length - 4)
    if action == 'selected':
        from dataclasses import replace
        track = doc.state.tracks[0].info.id
        doc.select(0, doc.state.length)
        doc.state = replace(doc.state, selected_clips=((track, 0, 10), (track, clips[0]['frames'], doc.state.length)))
    window.install_doc(doc)
    window.resize(1280, 800)
    window.workspaces.set_timeline_simple(simple)
    panel = window.playlists_panel
    window.library.show()
    window.library_tabs.setCurrentWidget(panel)
    paths = [canonical(item['path']) for item in clips]
    contents = [Path(p).read_bytes() for p in paths]
    watched = tmp_path / 'watched'
    watched.mkdir()
    if action == 'watched':
        identity = panel.store.create('Rushes', root=watched)
        panel.rebuild((identity, str(watched)))
    else:
        identity = panel.store.create('Review', [] if simple else paths[:1])
        panel.rebuild((identity, None))
    application.processEvents()
    wait_for(application, lambda: not panel.scans and not window.job)
    viewport = panel.files.viewport()
    assert viewport.isVisible() and panel.current[0] == identity
    before = doc.state, doc.signature(), list(doc.undo_stack)
    timeline = window.timeline

    def drag(release):
        start = point(timeline, clips[0]['frames'] + 10)
        target = timeline.mapFromGlobal(viewport.mapToGlobal(viewport.rect().center()))
        assert not timeline.rect().contains(target)
        QTest.mousePress(timeline, Qt.LeftButton, Qt.AltModifier, start)
        move_pointer(timeline, target, Qt.AltModifier)
        assert panel.clip_border.isVisible() == (action != 'watched')
        if action == 'escape':
            QTest.keyClick(timeline, Qt.Key_Escape)
        QTest.mouseRelease(timeline, Qt.LeftButton, release, target)
        assert not panel.clip_border.isVisible()
        application.processEvents()
        assert window.doc is doc and (doc.state, doc.signature(), doc.undo_stack) == before
        assert timeline.gesture is None and timeline.clip_preview.phase is None
        assert not window.job

    drag(Qt.NoModifier if action == 'release_alt' else Qt.AltModifier)
    if action in ('append', 'empty', 'range', 'selected'):
        expected = paths[1:] if action == 'empty' else paths
        assert panel.all_paths() == expected
        drag(Qt.AltModifier)
    else:
        expected = [] if action == 'watched' else paths[:1]
    assert panel.all_paths() == PlaylistStore(panel.store.path).files(identity) == expected
    assert not list(watched.iterdir())
    assert [Path(p).read_bytes() for p in paths] == contents
