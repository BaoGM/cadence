# SPDX-License-Identifier: GPL-3.0-only
import pytest
from PySide6.QtCore import QAbstractAnimation, QPoint, Qt
from PySide6.QtTest import QTest
from test_drawing import application, window
from test_timeline1152 import move_mouse


@pytest.mark.parametrize('blank', [False, True])
def test_track_preview_reverses_without_moving_targets(window, application, monkeypatch, blank):
    w = window
    monkeypatch.setattr(w, 'request_frame', lambda *args: None)
    w.add_media_track()
    w.expand_media_audio(w.doc.state.tracks[0].info.id, True)
    application.processEvents()
    t = w.timeline
    before = w.doc.state.tracks
    rows = list(t.media_rows())
    source, target = rows[::-1] if blank else rows
    key = source[0].info.id
    other = target[0].info.id
    x = int(t.x_for(12)) if blank else 50
    modifier = Qt.AltModifier if blank else Qt.NoModifier
    a = QPoint(x, source[1]+8)
    b = QPoint(x, target[1]+8)
    QTest.mousePress(t, Qt.LeftButton, modifier, a)
    assert t.reorder_preview is None
    move_mouse(t, x, b.y(), modifier)
    anim = t.reorder_preview
    anim.setCurrentTime(40)
    halfway = anim.positions
    for identity in (key, other):
        bounds = sorted([anim.origin[identity][0], anim.destination[identity][0]])
        assert bounds[0] < halfway[identity][0] < bounds[1]
    move_mouse(t, x, a.y(), modifier)
    assert anim.origin == halfway
    anim.setCurrentTime(anim.duration())
    assert anim.positions[key][0] == source[1]-3
    move_mouse(t, x, b.y(), modifier)
    anim.setCurrentTime(anim.duration())
    assert anim.positions[key][1] == source[2]
    assert anim.positions[other][1] == target[2]
    assert anim.positions[before[1].info.id][0] == t.media_top()
    assert list(t.media_rows()) == rows and w.doc.state.tracks == before
    QTest.keyClick(t, Qt.Key_Escape)
    QTest.mouseRelease(t, Qt.LeftButton, modifier, b)
    assert anim.destination is None and anim.state() == QAbstractAnimation.Stopped
    assert w.doc.state.tracks == before


def test_animated_track_survives_edge_scroll_and_cancels_outside(window, application, monkeypatch):
    w = window
    monkeypatch.setattr(w, 'request_frame', lambda *args: None)
    for _ in range(4):
        w.add_media_track()
    tracks = w.doc.state.tracks
    for track in (tracks[0], tracks[3]):
        w.expand_media_audio(track.info.id, True)
    application.processEvents()
    t = w.timeline
    t.track_scroll.setValue(0)
    before = w.doc.state.tracks
    height = t.height()
    QTest.mousePress(t, Qt.LeftButton, Qt.NoModifier, QPoint(50, t.media_top()+10))
    move_mouse(t, 50, height-6, Qt.NoModifier)
    anim = t.reorder_preview
    for step in range(4):
        if step:
            t.scroll_dragged_track()
        anim.setCurrentTime(anim.duration())
        visible = sorted(anim.rows(), key=lambda row: row[1])
        assert [row[0] for row in visible] == [before[step+1], before[0]]
        assert sum(row[2] for row in visible) == height-t.media_top()
        assert w.doc.state.tracks == before and t.height() == height
        assert not t.grab().isNull()
    move_mouse(t, 50, height+10, Qt.NoModifier)
    assert anim.destination is None and t.reorder_line is None
    QTest.mouseRelease(t, Qt.LeftButton, Qt.NoModifier, QPoint(50, height+10))
    assert w.doc.state.tracks == before and not t.reorder_timer.isActive()
