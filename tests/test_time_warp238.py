# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from model import Segment
from time_warp import mapping, METHODS
from time_warp_ui import WarpDialog, WarpPreview


@pytest.fixture
def editor(monkeypatch):
    app=QApplication.instance() or QApplication([])
    parent=QWidget()
    monkeypatch.setattr(WarpPreview,'start',lambda self:None)
    dlg=WarpDialog(parent,Segment('clip',10,51),dict(path='test.mov',frames=100))
    dlg.show()
    app.processEvents()
    try: yield dlg
    finally:
        dlg.reject()
        parent.close()
        parent.deleteLater()
        app.processEvents()


def move(widget,point,button=Qt.LeftButton,mod=Qt.NoModifier):
    event=QMouseEvent(QEvent.MouseMove,QPointF(point),QPointF(widget.mapToGlobal(point)),Qt.NoButton,button,mod)
    QApplication.sendEvent(widget,event)


def drag(widget,a,b,mod=Qt.NoModifier):
    QTest.mousePress(widget,Qt.LeftButton,mod,a)
    move(widget,b,mod=mod)
    QTest.mouseRelease(widget,Qt.LeftButton,mod,b)


def test_drag_near_line_creates_one_undoable_point(editor):
    g=editor.graph
    a=g.pixel(10,20).toPoint()
    a.setY(a.y()+9)
    b=a+(g.pixel(14,32)-g.pixel(10,20)).toPoint()
    QTest.mouseClick(g,Qt.LeftButton,Qt.NoModifier,a)
    assert editor.scrub.value()==10 and editor.curve==editor.initial
    drag(g,a,b)
    assert editor.curve[1]==(14,32,'held')
    move(g,a,Qt.NoButton)
    assert editor.curve[1]==(14,32,'held')
    assert len(editor.undo_values)==1
    editor.history(False)
    assert editor.curve==editor.initial
    editor.history(True)
    assert editor.curve[1]==(14,32,'held')
    editor.reset.click()
    assert editor.stored_curve()==()
    editor.history(False)
    assert editor.curve[1]==(14,32,'held')


def test_group_move_limits_delete_undo(editor):
    g=editor.graph
    p=lambda x,y:g.pixel(x,y).toPoint()
    editor.add_point(12,21.5)
    editor.add_point(18,33.5)
    editor.add_point(25,41)
    drag(g,p(20,37),p(9,18),Qt.ShiftModifier)
    assert editor.selection=={1,2}
    drag(g,p(12,21.5),p(22,25.5))
    assert editor.curve[1:3]==((18,25.5,'held'),(24,37.5,'held'))
    editor.history(False)
    assert editor.selection=={1,2}
    assert editor.curve[1][0]==12
    editor.y.setValue(49)
    assert editor.curve[2][1]==61
    QTest.mouseClick(g,Qt.LeftButton,Qt.ShiftModifier,p(0,10))
    assert editor.selection=={0,1,2}
    drag(g,p(12,49),p(16,54))
    assert editor.curve[1][:2]==(12,49)
    editor.remove.click()
    assert [x for x,_,_ in editor.curve]==[0,25,40]
    editor.history(False)
    assert editor.selection=={0,1,2}


def test_scrub_on_graph_and_images(editor):
    g=editor.graph
    drag(g,g.pixel(3,43).toPoint(),g.pixel(28,12).toPoint())
    assert editor.scrub.value()==28
    assert editor.curve==editor.initial
    for _,screen in editor.screens:
        a=screen.rect().center()
        b=a-QPointF(screen.width()/4,0).toPoint()
        drag(screen,a,b)
        move(screen,a,Qt.NoButton)
    assert editor.scrub.value()==8


def test_detail_mode_and_exact_refresh(editor):
    editor.add_point(20,20)
    editor.scrub.setValue(5)
    editor.change_method(METHODS.index('motion_detail'))
    assert mapping(editor.stored_curve(),15)==(12,.5,'motion_detail')
    g=editor.graph
    QTest.mousePress(g,Qt.LeftButton,Qt.NoModifier,g.pixel(7,40).toPoint())
    assert editor.draft and editor.worker.pending[-1]
    QTest.mouseRelease(g,Qt.LeftButton,Qt.NoModifier,g.pixel(7,40).toPoint())
    assert not editor.draft and not editor.worker.pending[-1]


@pytest.mark.parametrize('reverse',[False,True])
def test_visible_reset_preserves_hidden_frames(reverse):
    from time_warp_ui import merge_visible_curve,visible_curve
    clip=Segment('test',10,40,reversed=reverse,warp=((0,4,'motion_detail'),(48,18,'held')))
    reset=merge_visible_curve(clip,visible_curve(replace(clip,warp=())))
    for frame in range(49):
        if 10<=frame<40:
            assert mapping(reset,frame)[:2]==(frame,0)
        else:
            assert mapping(reset,frame)==pytest.approx(mapping(clip.warp,frame))
