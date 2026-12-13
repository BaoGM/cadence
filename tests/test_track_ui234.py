# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace

import av
import numpy as np
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from composite_media import MixedPCM, canvas_size, decode_layers, frame_layers
from media import PreviewReader, export_video
from model import Document, TimelinePCM, with_tracks
from test_drawing import application, window
from test_render1170 import clips
from test_tracks234 import five_tracks
from ui_text import tr


def wheel(widget, point, delta, pixels=0):
    event = QWheelEvent(QPointF(point), QPointF(widget.mapToGlobal(point)),
                        QPoint(0, pixels), QPoint(0, delta), Qt.NoButton,
                        Qt.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)
    assert event.isAccepted()


def visible(t):
    return [track.info.id for track, _, _ in t.media_rows()]


def test_five_empty_tracks_and_header_scroll(window, application):
    w = window
    w.install_doc(Document())
    t = w.timeline
    bar = t.track_scroll
    point = QPoint(42, t.media_top() + 12)
    action = w.add_track_button.defaultAction()
    for count in range(2, 6):
        if count == 3:
            menu = t.media_header_menu(point)
            next(a for a in menu.actions() if a.text() == tr('Ajouter une piste média')).trigger()
        else:
            action.trigger()
        application.processEvents()
        ids = [track.info.id for track in w.doc.state.tracks]
        assert len(ids) == count and visible(t) == ids[-2:]
        assert bar.isVisible() == (count > 2)
        assert bar.maximum() == count - 2
        assert action.isEnabled() == (count < 5)
        assert w.studio.track_count.text() == tr('{count} pistes média').format(count=count)
    menu = t.media_header_menu(point)
    assert not next(a for a in menu.actions() if a.text() == tr('Ajouter une piste média')).isEnabled()
    w.add_media_track()
    assert len(w.doc.state.tracks) == 5
    original = w.doc.state
    active = w.doc.active_track_id
    wheel(t, point, 60)
    wheel(t, point, 60)
    assert visible(t) == ids[2:4]
    wheel(t, point, 240)
    wheel(t, point, 120)
    w.refresh()
    assert visible(t) == ids[:2]
    assert w.doc.state is original and w.doc.active_track_id == active
    wheel(bar, bar.rect().center(), -120)
    assert visible(t) == ids[1:3]
    wheel(t, point, 0, -bar.height())
    assert visible(t) == ids[3:]
    w.edit_track_structure(w.doc.remove_media_track, ids[-1])
    assert action.isEnabled() and bar.maximum() == 2
    for identity in ids[2:4]:
        w.edit_track_structure(w.doc.remove_media_track, identity)
    assert not bar.isVisible() and visible(t) == ids[:2]


def test_visible_pair_selection_zoom_and_targets(window, application, monkeypatch):
    w = window
    doc, ids = five_tracks()
    monkeypatch.setattr(w, 'request_frame', lambda *a, **kw: None)
    w.install_doc(doc)
    t = w.timeline
    spot = QPoint(38, t.media_top() + 8)
    assert visible(t) == list(ids[3:])
    w.expand_media_audio(ids[-1], True)
    height = t.height()
    wheel(t, spot, 240)
    assert t.zoom == 1. and t.height() == height and visible(t) == list(ids[1:3])
    assert doc.selected_track_ids == (ids[4],)
    for (track, top, size), identity in zip(t.media_rows(), ids[1:3]):
        assert t.media_row_at(top - 3).info.id == identity
        assert t.media_row_at(top + size - 4).info.id == identity
        assert t.clip_trim.hit(QPointF(t.x_for(0)+1, top+4))[0].info.id == identity
        assert w.media_source_drops.target(QPointF(t.x_for(5), top+4))[0] == identity
    QTest.mouseClick(t, Qt.LeftButton, Qt.ControlModifier, spot)
    assert doc.selected_track_ids == (ids[1], ids[4])
    QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, QPoint(t.media_header_right()-17, spot.y()))
    assert [track.info.audio_enabled for track in doc.state.tracks] == [True, False, True, True, True]
    wheel(t, QPoint(round(t.x_for(8)), spot.y()), 120)
    assert t.zoom > 1 and visible(t) == list(ids[1:3])
    t.reset_view()
    wheel(t, spot, -240)
    last = list(t.media_rows())[-1]
    QTest.mouseDClick(t, Qt.LeftButton, Qt.NoModifier, QPoint(round(t.x_for(8)), last[1]+7))
    assert doc.active_track_id == ids[-1] and doc.state.selection == (0, 50)
    w.workspaces.switch('read')
    application.processEvents()
    assert t.simple and t.track_scroll.isHidden()
    for identity in ids:
        QTest.mouseClick(t, Qt.LeftButton, Qt.NoModifier, QPoint(37, t.media_top()+6))
        assert doc.active_track_id == identity
    w.workspaces.switch('edit')
    assert visible(t) == list(ids[3:])


def test_export_uses_fifth_track_and_mixes_all_five(application, clips, tmp_path):
    doc = Document()
    for i in range(5):
        if i:
            assert doc.add_media_track()
        doc.append_media([clips[int(i == 4)]])
    tracks = [replace(track, segments=(replace(track.segments[0], end=6*(i+1)),),
                      audio_segments=track.audio) if i < 4 else track
              for i, track in enumerate(doc.state.tracks)]
    state = with_tracks(doc.state, tracks)
    reader = PreviewReader()
    try:
        frames = [decode_layers(reader, frame_layers(state, doc.media, frame),
                                canvas_size(state, doc.media), None).compose() for frame in (0, 30)]
    finally:
        reader.close()
    assert frames[0][0, 0, 0] > 200 and frames[1][0, 0, 2] > 200
    parts = []
    for track in tracks:
        pcm = TimelinePCM(track.audio, doc.media, doc.fps)
        try:
            parts.append(np.frombuffer(pcm.read(0, 96000), dtype='<i2').astype(np.int32))
        finally:
            pcm.close()
    mixed = MixedPCM(state, doc.media, doc.fps)
    try:
        assert np.array_equal(np.frombuffer(mixed.read(0, 96000), dtype='<i2'),
                              np.clip(sum(parts), -32768, 32767))
    finally:
        mixed.close()
    output = tmp_path / 'five.mp4'
    export_video(state, doc.media, doc.fps, output)
    with av.open(str(output)) as stream:
        rendered = [frame.to_ndarray(format='rgb24') for frame in stream.decode(video=0)]
    assert len(rendered) == 48
    for index, reference in zip((0, 30), frames):
        assert np.abs(rendered[index].astype(int)-reference.astype(int)).mean() < 5
