# SPDX-License-Identifier: GPL-3.0-only
from threading import Event

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QInputDialog

from dataclasses import replace

from model import Document, Segment, locate
from test_drawing import application, window
from test_render1170 import clips
from test_sync1120 import pump
from test_tracks1170 import media
from ui_text import tr


def drop(widget, paths, point=None):
    point = point or widget.rect().center()
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    args = Qt.CopyAction | Qt.MoveAction, data, Qt.LeftButton, Qt.NoModifier
    for event in (QDragEnterEvent(point, *args), QDragMoveEvent(point, *args), QDropEvent(QPointF(point), *args)):
        QApplication.sendEvent(widget, event)
        assert event.isAccepted() and event.dropAction() == Qt.CopyAction


def test_external_drop_never_confirms_a_move(window, tmp_path, monkeypatch):
    from widgets import Viewer
    viewer = Viewer()
    received = []
    monkeypatch.setattr(window, 'drop_paths', received.append)
    viewer.fileDropped.connect(received.append)
    folder = tmp_path / 'originals'
    folder.mkdir()
    media = folder / 'original.mov'
    media.write_bytes(b'keep')
    data = QMimeData()
    paths = [folder.as_posix(), media.as_posix()]
    data.setUrls([QUrl.fromLocalFile(path) for path in paths])
    for target in (window, viewer):
        for actions in (Qt.MoveAction, Qt.MoveAction | Qt.CopyAction):
            received.clear()
            args = actions, data, Qt.LeftButton, Qt.ShiftModifier
            enter = QDragEnterEvent(QPoint(1, 1), *args)
            release = QDropEvent(QPointF(1, 1), *args)
            target.dragEnterEvent(enter)
            target.dropEvent(release)
            for event in (enter, release):
                assert event.proposedAction() == Qt.MoveAction
                if actions == Qt.MoveAction:
                    assert not event.isAccepted()
                else:
                    assert event.isAccepted() and event.dropAction() == Qt.CopyAction
            assert received == ([] if actions == Qt.MoveAction else [paths])
    assert media.read_bytes() == b'keep'


def test_explorer_drop_on_tab_headers_and_reference_queue(window, clips, application, tmp_path):
    w = window
    w.install_doc(Document())
    w.library.show()
    application.processEvents()
    bar = w.library_tabs.tabBar()
    paths = [entry['path'] for entry in clips]
    errors = []
    w.error = errors.append
    drop(bar, paths, bar.tabRect(1).center())
    pump(application, lambda: w.job is None, 30)
    assert not errors and w.doc.state.length == 0 and w.doc.dirty
    assert [w.media_list.item(i).toolTip() for i in range(2)] == paths
    assert w.doc.undo() and not w.doc.dirty and not w.doc.state.source_keys
    assert w.doc.redo()
    project = tmp_path / 'sources.cadence'
    w.doc.save(project)
    restored = Document.load(project)
    assert restored.state.length == 0 and restored.state.source_keys == w.doc.state.source_keys
    drop(w.media_list.viewport(), paths[:1])
    pump(application, lambda: w.job is None, 30)
    assert w.doc.state == restored.state and w.media_list.count() == 2
    w.add_media_track()
    first = w.doc.state.tracks[0]
    drop(bar, paths[::-1], bar.tabRect(0).center())
    pump(application, lambda: w.job is None, 30)
    assert w.doc.state.tracks[0] == first
    assert [w.doc.media[s.media]['path'] for s in w.doc.active_track.segments] == paths[::-1]
    assert w.playlist.count() == 2 and w.media_list.count() == 2
    drop(w.playlist.viewport(), paths[:1])
    pump(application, lambda: w.job is None, 30)
    assert w.playlist.count() == 3 and w.doc.state.tracks[0] == first
    before = w.doc.state
    drop(bar, paths[:1], bar.tabRect(w.reference_tab).center())
    pump(application, lambda: w.job is None, 30)
    drop(w.reference_list.viewport(), paths[1:])
    pump(application, lambda: w.job is None, 30)
    assert not errors and w.doc.state == before
    assert [entry['path'] for entry in w.reference_entries()] == paths


def test_library_drop_on_watched_subfolder_and_create_or_cancel(window, tmp_path, monkeypatch, application):
    panel = window.playlists_panel
    root = tmp_path / 'watch'
    child = root / 'rushes'
    child.mkdir(parents=True)
    source = tmp_path / 'shot.MOV'
    source.write_bytes(b'original')
    (child / source.name).write_bytes(b'existing')
    entry = panel.store.create('Suivi', root=root)
    saved = panel.store.create('Liste')
    panel.rebuild((entry, str(root)))
    window.library.show()
    window.library_tabs.setCurrentWidget(panel)
    tree = panel.tree
    parent = tree.currentItem()
    parent.setExpanded(True)
    pump(application, lambda: not panel.scans and parent.childCount() == 1)
    target = parent.child(0)
    from playlist_store import scan_folder
    snapshot = scan_folder(child)
    scanning, release = Event(), Event()
    def delayed_scan(path):
        if path == str(child) and not scanning.is_set():
            scanning.set()
            release.wait(5)
            return snapshot
        return scan_folder(path)
    monkeypatch.setattr('playlist_ui.scan_folder', delayed_scan)
    try:
        drop(tree.viewport(), [source], tree.visualItemRect(target).center())
        pump(application, lambda: scanning.is_set() and not window.job)
    finally:
        release.set()
    pump(application, lambda: not window.job and not panel.scans)
    copied = child / 'shot (2).MOV'
    assert copied.read_bytes() == source.read_bytes() and (child / source.name).read_bytes() == b'existing'
    assert str(copied) in panel.store.files(entry, str(child)) and not panel.store.files(entry, str(root))
    panel.rebuild((saved, None))
    drop(panel.files.viewport(), [source])
    assert panel.store.files(saved) == [str(source)]
    tree.setCurrentItem(tree.topLevelItem(1))
    before = panel.store.path.read_bytes()
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args: ('', False))
    drop(panel.files.viewport(), [source])
    assert panel.store.path.read_bytes() == before
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args: ('Rushes du jour', True))
    drop(window.library_tabs.tabBar(), [source], window.library_tabs.tabBar().tabRect(2).center())
    assert panel.store.entry(panel.current[0])['name'] == 'Rushes du jour'
    assert panel.all_paths() == [str(source)]


def test_context_delete_video_removes_empty_track_and_keeps_source(window, tmp_path):
    w = window
    w.doc.media['a']['has_audio'] = False
    w.add_media_track()
    other = w.doc.active_track
    w.select_media_track(w.doc.state.track_info.id)
    before = w.doc.state
    timeline = w.timeline
    menu = timeline.context_menu(QPoint(round(timeline.x_for(3)), timeline.track_y('video') + 8))
    next(action for item in menu.actions() if item.menu() for action in item.menu().actions() if action.text() == tr('Supprimer la vidéo')).trigger()
    menu.deleteLater()
    assert w.doc.state.tracks == (other,) and w.doc.state.length == 0
    assert not w.viewer.loaded
    assert w.media_list.count() == 1 and w.media_list.item(0).data(Qt.UserRole) == 'a'
    w.undo()
    assert w.doc.state == before
    w.redo()
    project = tmp_path / 'retained.cadence'
    w.doc.save(project)
    restored = Document.load(project)
    assert restored.state.source_keys == ('a',)
    assert restored.add_sources_to_track(other.info.id, ['a'])
    assert locate(restored.active_track.segments, 0) == ('a', 0)
    w.library_tabs.setCurrentIndex(1)
    w.media_list.setCurrentRow(0)
    w.remove_library_media()
    assert w.media_list.count() == 0
    w.undo()
    assert w.media_list.count() == 1


def test_video_only_delete_keeps_playable_audio_or_empty_default_track():
    doc = Document()
    doc.append_media([dict(media('mute', 7), has_audio=False)])
    assert doc.delete_track_range(0, 7, 'video')
    assert len(doc.state.tracks) == 1 and not doc.state.length and doc.state.source_keys == ('mute',)
    doc.append_media([dict(media('sound', 5), has_audio=True)])
    doc.add_media_track()
    other = doc.active_track
    doc.select_track(doc.state.track_info.id, extend=True)
    before = doc.state
    assert doc.delete_track_range(0, 5, 'video', linked=False)
    assert not doc.active_track.segments and doc.active_track.audio == before.audio
    assert doc.active_track.info.audio_expanded and doc.state.tracks[1] == other
    assert doc.undo() and doc.state == before


def test_context_delete_middle_and_last_linked_clip(window):
    doc = window.doc
    doc.append_media([dict(media('middle', 8), has_audio=True), dict(media('last', 7), has_audio=True)])
    start = doc.state.segments[0].length
    doc.state = replace(doc.state, frame_markers=(start+2, start+9))
    window.refresh()
    before = doc.state
    timeline = window.timeline
    window.link_tracks.setChecked(True)
    def remove_at(frame):
        menu = timeline.context_menu(QPoint(round(timeline.x_for(frame)), timeline.track_y('video') + 8))
        next(action for item in menu.actions() if item.menu() for action in item.menu().actions() if action.text() == tr('Supprimer la vidéo')).trigger()
        menu.deleteLater()
    remove_at(start+3)
    assert doc.state.segments == doc.state.audio == (before.segments[0], before.segments[2])
    assert doc.state.length == start+7 and doc.state.frame_markers == (start+1,)
    assert 'middle' in doc.state.source_keys
    window.undo()
    assert doc.state == before
    window.redo()
    remove_at(start+2)
    assert doc.state.segments == doc.state.audio == (before.segments[0],)
    remove_at(1)
    assert doc.state.length == 0 and not window.viewer.loaded


def test_video_ripple_preserves_independent_audio():
    doc = Document()
    doc.append_media([media('a', 8), media('b', 8), media('c', 8)])
    audio = (Segment('c', 0, 8), Segment('a', 0, 8), Segment('b', 0, 8))
    doc.state = replace(doc.state, audio_segments=audio)
    before = doc.state
    assert doc.delete_track_range(8, 16, 'video')
    assert doc.state.audio == audio and doc.state.segments == (before.segments[0], before.segments[2])
    assert doc.undo() and doc.state == before

    for linked in (True, False):
        audio = (Segment(None, 0, 16), Segment('a', 0, 8))
        doc.state = replace(before, audio_segments=audio)
        assert doc.delete_track_range(8, 16, 'video', linked=linked)
        assert doc.state.audio == audio and locate(doc.state.audio, 16) == ('a', 0)

    doc.state = replace(before, audio_segments=before.segments + (Segment('a', 0, 8),))
    assert doc.delete_track_range(8, 16, 'video')
    assert doc.state.audio == (before.segments[0], before.segments[2], Segment(None, 0, 8), Segment('a', 0, 8))
