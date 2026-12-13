# SPDX-License-Identifier: GPL-3.0-only
import gc

from PySide6.QtCore import Qt, QPoint, QCoreApplication, QEvent
from PySide6.QtTest import QTest

from test_drawing import application, window
from test_timeline1152 import move_mouse


def test_alt_whole_track_and_cancel(window, application, monkeypatch):
    w = window
    monkeypatch.setattr(w, 'request_frame', lambda *args, **kwargs: None)
    w.add_media_track()
    application.processEvents()
    t = w.timeline
    before = w.doc.state.tracks
    first, second = list(t.media_rows())
    x = int(t.track_left() + t.track_width() / 2)
    a, b = QPoint(x, first[1]+12), QPoint(x, second[1]+12)
    blank, occupied = (a,b) if not first[0].length else (b,a)
    for cancel in (True, False):
        QTest.mousePress(t, Qt.LeftButton, Qt.AltModifier, blank)
        move_mouse(t, x, occupied.y(), Qt.AltModifier)
        assert t.reorder_line is not None
        if cancel:
            QTest.keyClick(t, Qt.Key_Escape)
        QTest.mouseRelease(t, Qt.LeftButton, Qt.AltModifier, occupied)
        assert t.reorder_line is None
        assert w.doc.state.tracks == (before if cancel else before[::-1])
    w.undo()
    assert w.doc.state.tracks == before
    QTest.mousePress(t, Qt.LeftButton, Qt.AltModifier, occupied)
    assert t.media_title_drag is None
    QTest.mouseRelease(t, Qt.LeftButton, Qt.AltModifier, occupied)


def test_drag_track_across_scrolled_rows(window, application, monkeypatch):
    w = window
    monkeypatch.setattr(w, 'request_frame', lambda *args, **kwargs: None)
    for _ in range(4):
        w.add_media_track()
    application.processEvents()
    t = w.timeline
    t.track_scroll.setValue(0)
    before = w.doc.state.tracks
    start = QPoint(50, t.media_top()+12)
    end = QPoint(50, t.height()-7)
    QTest.mousePress(t, Qt.LeftButton, Qt.AltModifier, start)
    move_mouse(t, end.x(), end.y(), Qt.AltModifier)
    assert t.reorder_timer.isActive()
    for _ in range(3):
        t.scroll_dragged_track()
    QTest.mouseRelease(t, Qt.LeftButton, Qt.AltModifier, end)
    assert not t.reorder_timer.isActive()
    assert w.doc.state.tracks == before[1:]+before[:1]


def test_toolbar_language_roundtrips(window, application, monkeypatch):
    import ui_text
    w = window
    monkeypatch.setattr(w, 'request_frame', lambda *args, **kwargs: None)
    w.preferences['pin_read_bars'] = True
    c = w.studio
    before = w.doc.signature()
    translator = ui_text._qt_translator
    for mode in ('read', 'edit'):
        w.workspaces.switch(mode)
        if mode == 'read':
            c.headers.show_reader()
        for width in (640, 1150, 1916):
            w.resize(width, 780)
            for i in range(6):
                previous = ui_text.language()
                c.language_button.click()
                application.processEvents()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                if i % 2:
                    gc.collect()
                assert previous != ui_text.language()
                assert translator is ui_text._qt_translator
                assert w.doc.signature() == before
                assert c.file_group.x() > c.mode_group.geometry().right()
                assert abs(c.mode_group.geometry().center().x() - c.top.rect().center().x()) <= 1
                assert c.file_group.geometry().right() < (c.view.x() if mode == 'read' else c.options_divider.x())
                if mode == 'read':
                    assert all(b.toolButtonStyle() == Qt.ToolButtonIconOnly for b in c.file_buttons)
                assert c.mode_group.geometry().right() < c.options_divider.x()
                assert c.help_button.geometry().right() < c.language_divider.x() < c.language_button.x()
                if width == 1916:
                    assert all(b.isVisible() for b in c.file_buttons)
                    if mode == 'edit':
                        assert all(b.toolButtonStyle() == Qt.ToolButtonTextBesideIcon for b in c.file_buttons)
                    if mode == 'read':
                        assert w.editing_overflow.x() < c.media.x() < c.format.x() < c.mode_group.x()
    assert list(c.rail_buttons)[:9] == [
        'cursor', 'brush', 'eraser', 'text', 'arrow', 'rectangle', 'ellipse', 'lasso', 'translate']
    assert c.rail_buttons['picker'].y() > c.rail_buttons['translate'].y()
