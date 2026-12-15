# SPDX-License-Identifier: GPL-3.0-only
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from test_drawing import application, window


def test_resize_transport_and_restore(window, application):
    w = window
    w.resize(1680, 960)
    w.set_layout_editable(True)
    c = w.compact_transport
    grip = c.grip
    QTest.qWait(80)
    start = grip.rect().center()
    initial = w.doc.state
    QTest.mousePress(grip, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseRelease(grip, Qt.LeftButton, Qt.NoModifier, start - QPoint(0, 16))
    QTest.qWait(90)
    assert w.doc.state is initial and not c.scrubbing
    assert w.settings.value('playback/controlSize', type=int) == c.size == 48
    assert w.play_btn.height() == w.compare_cycle_btn.height() == 45
    assert w.volume.speaker.iconSize().width() == 26
    for mode in ('read', 'edit'):
        w.workspaces.switch(mode)
        w.set_layout_editable(True)
        QTest.qWait(110)
        assert c.size == 48
        assert grip.cursor().shape() == Qt.SizeVerCursor
        assert grip.size().width() == c.strip.width()
        assert grip.geometry().top() == 0
        assert 3 <= grip.height() <= 7
        for x in (4, c.strip.width() // 2, c.strip.width() - 5):
            assert c.strip.childAt(x, 2) is grip
        assert c.strip.childAt(8, c.strip.height() // 2) is not grip
    QTest.mouseDClick(grip, Qt.LeftButton, Qt.NoModifier, start)
    QTest.qWait(90)
    assert w.settings.value('playback/controlSize', type=int) == c.size == 32
    assert w.play_btn.height() == w.compare_cycle_btn.height() == 30
    grip.setFocus()
    QTest.keyClick(grip, Qt.Key_Down)
    QTest.qWait(80)
    assert c.size == 30
    QTest.keyClick(grip, Qt.Key_Home)
    QTest.qWait(80)
    assert c.size == 32


def test_transport_adapts_to_space_and_returns_to_saved_scale(window, application):
    w = window
    c = w.compact_transport
    c.set_size(72, True)
    for mode in ('read', 'edit'):
        w.workspaces.switch(mode)
        for width, height in ((640,400),(800,450),(960,500),(1080,720),(1680,960)):
            w.resize(width, height)
            # A workspace resize also queues sidebar and toolbar transitions.
            # Wait for the strip's deferred layout to settle before measuring it.
            QTest.qWait(140)
            for _ in range(60):
                if not c.relayout.isActive():
                    break
                QTest.qWait(30)
            assert not c.relayout.isActive()
            assert w.size().width() <= width and w.size().height() <= height
            assert w.viewer.height() >= 70 and c.size <= 72
            assert w.settings.value('playback/controlSize', type=int) == 72
            if width == 1680:
                assert c.size == 72
            view = c.controls.viewport()
            for b in (w.previous_key_btn, w.previous_frame_btn, w.play_btn, w.next_frame_btn,
                      w.next_key_btn, w.loop_btn, w.compare_cycle_btn, w.compare_swap_btn):
                assert view.rect().contains(QRect(b.mapTo(view, QPoint()), b.size()))
            for panel in (c.left, c.right):
                assert not panel.geometry().intersects(c.controls.geometry())
                if panel is c.right or not panel.geometry().isEmpty():
                    assert c.strip.rect().contains(panel.geometry())


def test_transport_border_menu_resets_size(window, application):
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QMenu
    from ui_text import tr
    window.set_layout_editable(True)
    c = window.compact_transport
    c.set_size(48, True)
    QTest.qWait(120)
    chosen = []
    def select_reset():
        menu = application.activePopupWidget()
        if isinstance(menu, QMenu):
            actions = menu.actions()
            chosen.extend(action.text() for action in actions)
            menu.close()
            if len(actions) == 1:
                actions[0].trigger()
    QTimer.singleShot(50, select_reset)
    pos = c.grip.rect().center()
    event = QContextMenuEvent(QContextMenuEvent.Mouse, pos, c.grip.mapToGlobal(pos))
    application.sendEvent(c.grip, event)
    QTest.qWait(80)
    assert chosen == [tr('Rétablir la taille des commandes de lecture')]
    assert c.size == c.preferred == window.settings.value('playback/controlSize', type=int) == 32


def test_locked_edge_and_profile_changes(window, application):
    w = window
    w.resize(1680,960)
    c = w.compact_transport
    c.set_size(48, True)
    QTest.qWait(120)
    g = c.grip
    start = g.rect().center()
    assert not g.isVisible() and not g.isEnabled()
    assert c.strip.childAt(start) is not g
    QTest.mouseDClick(g, Qt.LeftButton, Qt.NoModifier, start)
    QTest.keyClick(g, Qt.Key_Down)
    assert c.preferred == 48
    w.layout_action.trigger()
    QTest.qWait(90)
    assert w.layout_editable and g.isVisible() and g.isEnabled()
    QTest.mousePress(g, Qt.LeftButton, Qt.NoModifier, start)
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent, QPointF
    point = start-QPoint(0,10)
    event = QMouseEvent(QEvent.MouseMove, QPointF(point), QPointF(g.mapToGlobal(point)),
                        Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    application.sendEvent(g,event)
    assert c.preferred == 58
    w.layout_action.trigger()
    QTest.mouseRelease(g, Qt.LeftButton, Qt.NoModifier, point)
    assert g.origin is None and not g.isVisible() and c.preferred == 48
    assert w.settings.value('playback/controlSize',type=int)==48
    w.workspaces.switch('read')
    assert not g.isEnabled()
    w.layout_action.trigger()
    assert g.isEnabled()
    w.workspaces.switch('edit')
    assert not g.isEnabled()
    w.workspaces.switch('read')
    assert g.isEnabled()
    w.workspaces.reset(True)
    assert not g.isEnabled() and c.preferred==32


def test_transport_vertical_balance_and_neutral_resize(window, application):
    w = window
    c = w.compact_transport
    w.resize(1680,960)
    for mode in ('read','edit'):
        w.workspaces.switch(mode)
        w.set_layout_editable(False)
        QTest.qWait(150)
        for size in (24,32,49,72):
            c.set_size(size,False)
            QTest.qWait(85)
            for b in (w.play_btn,w.loop_btn,w.compare_swap_btn,w.compare_cycle_btn,w.volume):
                top=b.mapTo(c.strip,QPoint()).y()
                assert abs(2*top+b.height()-c.strip.height())<=1
        w.set_layout_editable(True)
        QTest.qWait(110)
        g=c.grip
        assert c.controls.y() >= g.height() and c.right.y() >= g.height()
        corner=QRect(0,0,g.width(),g.height())
        background=c.strip.grab(corner).toImage()
        assert background.pixelColor(4,0)==background.pixelColor(4,g.height()-1)
        line=[x for x in range(g.width()) if background.pixelColor(x,2)!=background.pixelColor(4,2)]
        assert len(line)==72 and abs(line[0]+line[-1]+1-g.width())<=1
        QTest.mouseMove(g,QPoint(4,2))
        QTest.mousePress(g, Qt.LeftButton, Qt.NoModifier, QPoint(4,2))
        assert c.strip.grab(corner).toImage()==background
        QTest.mouseRelease(g, Qt.LeftButton, Qt.NoModifier, QPoint(4,2))
        w.set_layout_editable(False)
        QTest.qWait(90)
        assert not g.isVisible() and c.controls.y()==0 and c.strip.height()==72
