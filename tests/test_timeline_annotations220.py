# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from clip_trim import trim_media
from drawing import DrawingKey, Mark
from model import Document, Segment, State
from test_timeline200 import application, move_pointer, timeline
from timeline_skin import marker_areas, marker_grips, marker_grip_at


def document():
    doc=Document()
    doc.media={'a':dict(id='a',fps='24',frames=40,path='a.mov',name='A')}
    doc.state=State((Segment('a',0,10),Segment('a',15,30,cut_before=True)),
                    drawings=(DrawingKey(10,14,(Mark(points=((.3,.4,1),)),)),), frame_markers=(2,10,20),
                    marker_names=((10,'Contact'),), marker_notes=((10,4,'Pose 👋'),),
                    marker_styles=((10,((5,7,1),)),))
    return doc


def check_contact(state,start,duration):
    assert dict(state.marker_names)[start]=='Contact'
    assert (start,duration,'Pose 👋') in state.marker_notes
    assert dict(state.marker_styles)[start]==((5,7,1),)
    assert any((k.start,k.end)==(start,start+duration) for k in state.drawings)


@pytest.mark.parametrize('operation', ['cut','duplicate','move','gap','insert','delete','trim','gap_move'])
def test_video_edit_carries_annotations_and_roundtrips(tmp_path,operation):
    doc=document()
    if operation=='gap_move':
        doc.state=replace(doc.state,segments=(Segment(None,0,10),doc.state.segments[-1]))
    original=doc.state
    if operation=='cut':
        doc.select(10,14)
        assert doc.cut()==4 and doc.state.frame_markers==(2,16)
        doc.state=replace(doc.state,position=21)
        assert doc.paste()
        start=21
    elif operation=='duplicate':
        assert doc.duplicate_range(10,14,0)
        check_contact(doc.state,14,4)
        start=0
    elif operation in ('move','gap_move'):
        assert doc.move_range(10,14,0,leave_gap=operation=='gap_move')
        start=0
    elif operation=='gap':
        doc.state=replace(doc.state,position=10)
        assert doc.insert_gap(7)
        start=17
    elif operation=='insert':
        assert doc.insert_track_sources(doc.active_track_id,[dict(doc.media['a'],id='b',frames=7)],10)
        start=17
    elif operation=='delete':
        assert doc.delete_ranges([(0,2),(4,7)])
        start=5
    else:
        assert trim_media(doc,doc.active_track_id,'video',1,True,-3,True)
        start=13
    check_contact(doc.state,start,4)
    path=tmp_path/'review.cadence'
    doc.save(path)
    assert Document.load(path).state==doc.state
    edited=doc.state
    assert doc.undo() and doc.redo() and doc.state==edited
    assert edited.drawings!=original.drawings


def test_partial_cut_clips_and_merges_overlapping_comments():
    doc=document()
    doc.state=replace(doc.state,frame_markers=(8,10),marker_notes=((8,9,'A👋'),(10,7,'B')),
                      marker_names=((8,'A'),(10,'B')),marker_styles=((8,((0,3,1),)),(10,((0,1,2),))))
    doc.select(0,12)
    original=doc.state
    assert doc.delete()
    assert doc.state.frame_markers==(0,) and doc.state.marker_names==((0,'A / B'),)
    assert doc.state.marker_notes==((0,5,'A👋\n\nB'),)
    assert doc.state.marker_styles==((0,((0,3,1),(5,6,2))),)
    assert doc.undo() and doc.state==original


def test_ctrl_resize_marker_move_and_plain_drag(timeline):
    t,doc=timeline
    doc.state=replace(doc.state,frame_markers=(20,42),marker_notes=((20,8,'Pose'),),
                      marker_names=((20,'Contact'),),marker_styles=((20,((0,1,1),)),))
    def refresh(): t.set_document(doc.state,doc.media,24)
    t.markerResized.connect(lambda *args:(doc.resize_marker(*args),refresh()))
    t.markerMoved.connect(lambda *args:(doc.move_marker(*args),refresh()))
    refresh()
    def handle(part):
        grip=next(g for g in marker_grips(t) if g[0]==20 and g[2]==part)
        point=QPoint(round(grip[3]),round(grip[4]-1))
        assert marker_grip_at(t,point)[:3]==grip[:3]
        return point
    def drag(point,delta,modifier):
        end=point+QPoint(round(t.x_for(delta)-t.x_for(0)),0)
        QTest.mousePress(t,Qt.LeftButton,modifier,point)
        move_pointer(t,end,modifier)
        QTest.mouseRelease(t,Qt.LeftButton,modifier,end)
    original=doc.state
    body=next(marker_areas(t))[2].center().toPoint()
    drag(body,10,Qt.NoModifier)
    drag(handle('right'),10,Qt.NoModifier)
    assert doc.state==original and not doc.undo_stack
    drag(handle('left'),-6,Qt.ControlModifier)
    assert doc.state.frame_markers==(14,42)
    assert doc.state.marker_notes==((14,14,'Pose'),) and dict(doc.state.marker_styles)[14]==((0,1,1),)
    assert doc.undo()
    refresh()
    drag(handle('right'),-20,Qt.ControlModifier)
    assert doc.state.marker_notes==((20,1,'Pose'),)
    assert doc.undo() and doc.state==original
    refresh()
    drag(body,150,Qt.ControlModifier)
    assert doc.state.marker_notes==((doc.state.length-8,8,'Pose'),)
    assert doc.undo() and doc.state==original


def test_plain_drag_drawing_handle_cannot_resize(timeline):
    t,doc=timeline
    original=doc.state
    y=t.track_y('drawing')+2
    start,end=QPoint(round(t.x_for(24)),y),QPoint(round(t.x_for(32)),y)
    QTest.mousePress(t,Qt.LeftButton,Qt.NoModifier,start)
    move_pointer(t,end,Qt.NoModifier)
    assert t.drawing_track.preview is None
    QTest.mouseRelease(t,Qt.LeftButton,Qt.NoModifier,end)
    assert doc.state==original and not doc.undo_stack


def test_adjacent_marker_handles_remain_individually_reachable(timeline):
    t,doc=timeline
    doc.state=replace(doc.state,frame_markers=(20,28),marker_notes=((20,8,''),(28,3,'')))
    t.set_document(doc.state,doc.media,24)
    for grip in marker_grips(t):
        x,y=grip[3:]
        assert marker_grip_at(t,QPoint(round(x),round(y)))[:3]==grip[:3]


@pytest.mark.parametrize('frame,height',[(33,.15),(39,.55),(42,.95)])
def test_ctrl_drag_from_unlabelled_span_keeps_duration_and_comment(timeline,frame,height):
    t,doc=timeline
    doc.state=replace(doc.state,frame_markers=(20,),marker_notes=((20,24,'Pose'),))
    t.set_document(doc.state,doc.media,24)
    t.markerMoved.connect(doc.move_marker)
    area=next(marker_areas(t))[2]
    start=QPoint(round(t.x_for(frame)),round(area.top()+area.height()*height))
    end=start+QPoint(round(t.x_for(7)-t.x_for(0)),0)
    QTest.mousePress(t,Qt.LeftButton,Qt.ControlModifier,start)
    move_pointer(t,end,Qt.ControlModifier)
    QTest.mouseRelease(t,Qt.LeftButton,Qt.ControlModifier,end)
    assert doc.state.frame_markers==(27,) and doc.state.marker_notes==((27,24,'Pose'),)
