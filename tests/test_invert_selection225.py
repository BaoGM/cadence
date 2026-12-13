# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint

from model import Document, MediaTrack, Segment, State, TrackInfo, locate
from test_drawing import application, window


def test_complement_is_an_involution_for_every_frame_mask():
    doc = Document()
    length = 7
    identity = doc.active_track_id
    for mask in range(1 << length):
        chosen = {frame for frame in range(length) if mask & (1 << frame)}
        spans = tuple((identity, frame, frame+1) for frame in sorted(chosen))
        doc.state = State((Segment('a', 0, length),), position=3,
                          selection=spans[0][1:] if spans else None, selected_clips=spans)
        for expected in (set(range(length)) - chosen, chosen):
            doc.invert_selection()
            selected = {frame for a,b in doc.state.selection_ranges() for frame in range(a,b)}
            assert selected == expected
            assert doc.state.position == 3
            assert bool(doc.state.selection) == bool(expected)
        assert not doc.undo_stack
    doc.state = State()
    doc.invert_selection()
    assert doc.state == State()


def test_disjoint_edits_keep_the_excluded_source_frames_and_annotations():
    doc = Document()
    doc.state = State((Segment('a', 0, 10),), frame_markers=(1, 4, 8))
    doc.select(3, 7)
    doc.invert_selection()
    selected_state = doc.state
    assert selected_state.selection_ranges() == ((0,3), (7,10))
    assert doc.cut() == 6
    assert [locate(doc.clipboard,f)[1] for f in range(6)] == [0,1,2,7,8,9]
    assert doc.state.segments == (Segment('a',3,7),)
    assert doc.state.frame_markers == (1,)
    assert doc.undo() and doc.state == selected_state
    assert doc.delete() and doc.state.segments == (Segment('a',3,7),)


def test_complement_keeps_target_tracks_even_when_one_becomes_empty():
    doc = Document()
    first = doc.active_track_id
    other = MediaTrack(TrackInfo('other', audio_enabled=False), (Segment('b', 0, 12),))
    doc.state = State((Segment('a', 0, 8),), second_track=other, selection=(0,12),
                      selected_clips=((first,0,12), ('other',4,7)))
    doc.select_track('other', extend=True)
    doc.invert_selection()
    assert doc.state.selection_ranges(first) == ()
    assert doc.state.selection_ranges('other') == ((0,4),(7,12))
    assert doc.selected_track_ids == (first,'other')
    assert doc.copy() == 9 and set(doc.track_clipboards) == {'other'}
    assert doc.delete() and doc.state.tracks[0].segments == (Segment('a',0,8),)
    assert doc.state.tracks[1].segments == (Segment('b',4,7),)
    assert doc.undo()
    doc.invert_selection()
    assert doc.state.selection_ranges(first) == ((0,12),)
    assert doc.state.selection_ranges('other') == ((4,7),)
    doc.select_track(first)
    doc.select(0,8)
    doc.invert_selection()
    assert doc.state.selection_ranges(first) == ((8,12),)
    assert not doc.state.selection_ranges('other')


def test_context_audio_edit_skips_excluded_frames_on_other_tracks():
    doc = Document()
    first = doc.active_track_id
    other = MediaTrack(TrackInfo('other'), (Segment('b', 0, 10),))
    doc.state = State((Segment('a', 0, 10),), second_track=other, selection=(0,4),
                      selected_clips=((first,0,4), ('other',7,10)))
    doc.select_track('other', extend=True)
    doc.invert_selection()
    assert doc.active_track_id == 'other' and doc.fragment_track_ids(0,7) == ('other',)
    assert doc.delete_track_range(0,7,'audio')
    assert doc.state.tracks[0].audio == (Segment('a',0,10),)
    assert doc.state.tracks[1].audio == (Segment(None,0,7),Segment('b',7,10))


@pytest.mark.parametrize('simple', [False, True])
def test_context_targets_partial_clips_and_media_delete_uses_the_selection(window, simple):
    w = window
    w.request_frame = lambda: None
    w.workspaces.set_timeline_simple(simple)
    t = w.timeline
    w.select(8,20)
    y = round(t.simple_track_rect().center().y()) if simple else t.track_y('video')+8
    def point(frame):
        return QPoint(round(t.x_for(frame+.25)), y)
    menu = t.context_menu(point(12))
    try:
        next(a for a in menu.actions() if a.data()=='invert_selection').trigger()
    finally:
        menu.deleteLater()
    assert w.doc.state.selection_ranges() == ((0,8),(20,30))
    for frame, expected in ((2,(0,8)), (12,(8,20)), (25,(20,30))):
        pos = point(frame)
        assert t.context_target(pos.x(),pos.y()) == (*expected,'video')
    menu = t.context_menu(point(25))
    try:
        from ui_text import tr
        next(a for item in menu.actions() if item.menu() for a in item.menu().actions() if a.text()==tr('Supprimer le média')).trigger()
    finally:
        menu.deleteLater()
    assert w.doc.state.segments == (Segment('a',8,20),)
    assert w.doc.undo() and w.doc.state.selection_ranges() == ((0,8),(20,30))


def test_drawings_and_text_keep_their_own_edit_state(window):
    w = window
    w.request_frame = lambda: None
    w.select(8,20)
    w.timeline.selection_track = 'drawing'
    w.playlists_panel.files.setFocus()
    w.drawing.selection.gesture = 'translate'
    before = w.doc.state
    w.invert_selection()
    assert w.doc.state is before
    w.drawing.selection.gesture = None
    w.invert_selection()
    assert w.timeline.selection_track == 'video'
    assert w.timeline.hasFocus()
    assert w.doc.state.selection_ranges() == ((0,8),(20,30))
    w.doc.state = replace(w.doc.state, frame_markers=(2,12,24))
    w.drawing.delete_markers()
    assert w.doc.state.frame_markers == (12,)
    w.exp_spin.setFocus()
    before = w.doc.state
    w.invert_selection()
    assert w.doc.state is before
