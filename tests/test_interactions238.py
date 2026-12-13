# SPDX-License-Identifier: GPL-3.0-only
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QFrame
from PySide6.QtTest import QTest
import pytest
from test_timeline1152 import application, timeline, move_mouse
from test_drawing import window


def hover(widget, point):
    QApplication.sendEvent(widget, QMouseEvent(QEvent.MouseMove, QPointF(point),
        QPointF(widget.mapToGlobal(point)), Qt.NoButton, Qt.NoButton, Qt.NoModifier))


@pytest.mark.parametrize('lane', ['ruler', 'media', 'drawing', 'band'])
@pytest.mark.parametrize('lost', [False, True])
def test_release_never_seeks_to_hover(timeline, lane, lost):
    t, _ = timeline
    surface = t
    if lane == 'band':
        surface = QFrame(t)
        surface.setGeometry(0,0,t.width(),20)
        t.install_scrub_band(surface)
        surface.show()
    y = dict(ruler=t.ruler_y()+7, media=t.media_top()+10, drawing=t.track_y('drawing'), band=7)[lane]
    point = QPoint(round(t.x_for(15.5)), y)
    distant = QPoint(round(t.x_for(80.5)), y)
    frames, ends = [], []
    t.seek.connect(frames.append)
    t.scrubFinished.connect(lambda:ends.append(True))
    QTest.mousePress(surface, Qt.LeftButton, Qt.NoModifier, point)
    assert frames == [15]
    if lost:
        hover(surface,distant)
    QTest.mouseRelease(surface, Qt.LeftButton, Qt.NoModifier, distant)
    hover(surface,distant)
    assert frames == [15] and ends == [True]


def test_real_drag_still_seeks(timeline):
    t,_ = timeline
    y=t.ruler_y()+8
    point=QPoint(round(t.x_for(15.5)), y)
    frames=[]
    t.seek.connect(frames.append)
    QTest.mousePress(t,Qt.LeftButton,Qt.NoModifier,point)
    move_mouse(t,round(t.x_for(36.5)),y,Qt.NoModifier)
    QTest.mouseRelease(t,Qt.LeftButton,Qt.NoModifier,point)
    hover(t,point)
    assert frames==[15,36]


def test_top_rows_and_options(window,application):
    w=window
    c=w.studio
    for mode in ('read','edit','read','edit'):
        w.workspaces.switch(mode)
        application.processEvents()
        assert c.view.parentWidget() is (c.top if mode=='read' else c.edit_header)
        assert c.capture_button.defaultAction() is w.action_registry['Fichier/Capturer l’écran…'][0]
        button=c.mode_buttons[mode]
        button.customContextMenuRequested.emit(QPoint(2,2))
        menu=application.activePopupWidget()
        assert len(menu.actions())==4
        menu.actions()[-1].trigger()
        assert w.playback_mode=='once'
        menu.close()
    area=w.viewer_workspace
    assert area.menuWidget() is c.edit_header
    assert c.view.mapTo(area,QPoint())==QPoint()
    assert c.view.width()==area.width()
    assert w.edit_toolbar.mapTo(area,QPoint()).y()>=c.view.height()
    assert w.library.y()==area.y()==w.drawing.panel.y()
    cursor=c.rail_buttons['cursor']
    assert cursor.size()==c.dock_button.size()
    assert cursor.mapTo(w,QPoint()).x()==c.dock_button.mapTo(w,QPoint()).x()
    assert w.library.geometry().right()<area.x()
    assert area.geometry().right()<w.drawing.panel.x()
    assert w.timeline.ruler_height()==w.timeline.drawing_lane_height==w.timeline.marker_lane_height


def test_preview_copy_keeps_current_view(window,monkeypatch):
    from PySide6.QtGui import QGuiApplication
    w=window
    images=[]
    class Clipboard:
        def setImage(self,image):
            images.append(image)
    monkeypatch.setattr(QGuiApplication,'clipboard',lambda:Clipboard())
    before=w.doc.state
    w.studio.copy_preview()
    assert len(images)==1 and not images[0].isNull()
    assert images[0].deviceIndependentSize().toSize()==w.viewer.size()
    assert w.doc.state is before
