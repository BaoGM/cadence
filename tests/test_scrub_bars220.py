# SPDX-License-Identifier: GPL-3.0-only
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QWidget
from PySide6.QtTest import QTest

from drag import ContinuousDrag
from test_drawing import application, window


@pytest.mark.parametrize("direction", [-1, 1])
def test_scrub_reverses_after_repeated_screen_wraps(application, direction):
    screen = QRect(0, 0, 301, 101)
    center = QPointF(screen.center())
    edge = QPointF(0 if direction < 0 else screen.right(), center.y())
    recentered = []
    drag = ContinuousDrag(center, warp=recentered.append, screen_rect=screen)
    end = 0 if direction < 0 else 10
    for _ in range(5):
        assert drag.scrub_frame(edge, 5, 25, 10) == end
        assert drag.scrub_frame(center, 5, 25, 10) == end
    assert len(recentered) == 5
    assert drag.scrub_frame(center - QPointF(25 * direction, 0), 5, 25, 10) == end - direction


@pytest.mark.parametrize("surface", ["viewer", "transport", "timeline"])
def test_scrub_surface_reverses_at_either_limit(window, surface, monkeypatch):
    w = window
    monkeypatch.setattr(w, "request_frame", lambda: None)
    w.seek(10)
    if surface == "timeline":
        from math import ceil
        widget = w.timeline
        widget.simple = False
        local = QPointF(widget.x_for(10), widget.track_y("video") + 4)
        step = ceil(widget.track_width() / widget.span())
        last = w.doc.state.length - 1
    elif surface == "viewer":
        widget = w.viewer
        local = QPointF(widget.rect().center())
        step, last = w.viewer.scrub_pixels, w.doc.state.length
        w.drawing.choose_tool("cursor")
    else:
        widget = w.compact_transport.strip
        local = QPointF(10, widget.height() // 2)
        step, last = w.viewer.scrub_pixels, w.doc.state.length
    start = QPointF(widget.mapToGlobal(local.toPoint()))

    def send(kind, delta, button=Qt.NoButton):
        ev = QMouseEvent(kind, local, start+QPointF(delta, 0), button, Qt.LeftButton, Qt.NoModifier)
        from PySide6.QtWidgets import QApplication
        QApplication.sendEvent(widget, ev)

    send(QEvent.MouseButtonPress, 0, Qt.LeftButton)
    try:
        for sign, target in [(1,last), (-1,0)]:
            send(QEvent.MouseMove, 100000 * sign)
            assert w.doc.state.position == target
            send(QEvent.MouseMove, (100000 - step) * sign)
            moved_inward = (target - w.doc.state.position) * sign
            # Timeline positions are floored; the first integral pixel step can span two frames.
            assert 1 <= moved_inward <= (2 if surface == "timeline" else 1)
    finally:
        send(QEvent.MouseButtonRelease, (-100000 + step), Qt.LeftButton)


def test_reader_bars_focus_menu_and_pin(window, application):
    w = window
    w.resize(760, 530)
    w.move(5, 5)
    w.workspaces.switch("read")
    w.activateWindow()
    QTest.qWait(20)
    chrome = w.studio
    headers = chrome.headers
    other = QWidget()
    try:
        other.setGeometry(w.frameGeometry())
        other.show()
        other.activateWindow()
        QTest.qWait(25)
        assert application.activeWindow() is other
        for area in headers.geometries() * 3:
            headers.update_hover(area.center())
            assert not headers.top.isVisible() and not headers.ruler.isVisible()
        other.move(w.frameGeometry().right() + 50, 0)
        application.processEvents()
        assert headers.timer.isActive()
        for area, widget in zip(headers.geometries(), (chrome.top, chrome.timeline_bar)):
            other.activateWindow()
            application.processEvents()
            assert application.activeWindow() is other
            for _ in range(3):
                headers.update_hover(area.center())
                assert widget.isVisible()
            if application.platformName() == 'windows':
                assert application.activeWindow() is other
        w.apply_preferences(dict(w.preferences, pin_read_bars=True))
        headers.update_hover(QPoint(-2000,-2000))
        assert chrome.top.isVisible() and chrome.timeline_bar.isVisible()
        assert chrome.top.parentWidget() is chrome.top_slot and w.editing_overflow.isVisible()
        w.workspaces.switch("edit")
        w.workspaces.switch("read")
        assert chrome.top.parentWidget() is chrome.top_slot
        w.apply_preferences(dict(w.preferences, pin_read_bars=False))
        w.activateWindow()
        QTest.qWait(20)
        headers.update_hover(headers.geometries()[0].center())
        assert headers.top.isVisible() and w.editing_overflow.isVisible()
    finally:
        other.close()
