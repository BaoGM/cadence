# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import asdict, replace
from fractions import Fraction
from random import Random

import numpy as np
import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QRegion

from composite_media import canvas_size, frame_layers
from drawing import DrawingKey, Mark
from model import Document, MediaTrack, Segment, State, TrackInfo, clip_at
from scrub_audio import ScrubAudio
from test_drawing import application, pixels
from widgets import Timeline


def test_indexed_lookup_matches_linear_reference_including_gaps_and_unlinked_audio():
    rng = Random(251)
    for count in (0, 1, 15, 16, 17, 200):
        video = tuple(Segment(None if i % 9 == 0 else str(i), 4, rng.randrange(4, 17),
                              reversed=i % 2 == 0, muted=i % 11 == 0) for i in range(count))
        audio = tuple(reversed(video)) + (Segment('audio', 20, 37),)
        for sound in (None, audio):
            track = MediaTrack(TrackInfo(), video, sound)
            for frame in range(-1, track.length + 2):
                assert track.clip_at(frame) == clip_at(list(video), frame)
                assert track.clip_at(frame, audio=True) == clip_at(list(track.audio), frame)
            assert track.clip_at(track.length) is None
        mutable = list(video)
        temporary = MediaTrack(TrackInfo(), mutable)
        assert temporary.clip_at(7) == clip_at(mutable, 7)
        mutable[:0] = [Segment('added', 0, 12)]
        assert temporary.clip_at(7)[2] is mutable[0]


def test_navigation_reuses_immutable_indexes_but_reads_live_media_and_history():
    doc = Document()
    video = tuple(Segment('a', i, i+3, reversed=True) for i in range(32))
    lower = MediaTrack(TrackInfo('other'), (Segment('b', 0, 17),))
    doc.state = state = State(video, second_track=lower, frame_markers=(1, 46), marker_notes=((1, 5, 'alpha'),))
    doc.media = {'b': dict(width=30, height=10), 'a': dict(width=40, height=20)}
    data = asdict(state)
    assert canvas_size(state, doc.media) == (30, 10)
    assert frame_layers(state, doc.media, 2)[0][-1] == 0
    moved = state.at_position(66)
    assert moved.tracks is state.tracks and moved.length == 96
    assert moved.tracks[0].clip_at(66) == (22,66,video[22])
    assert asdict(moved) == dict(data, position=66)
    assert asdict(state) == data
    doc.media['b']['width'] = 35
    assert canvas_size(moved, doc.media) == (35, 10)
    doc.media['b'] = doc.media.pop('b')
    assert canvas_size(moved, doc.media) == (40, 20)
    doc.state = moved
    assert doc.commit('Test', replace(moved, segments=video[:16]))
    assert doc.state.length == 48 and doc.state.tracks[0].clip_at(66) is None
    assert doc.state.marker_notes is state.marker_notes
    assert doc.undo() and doc.state.tracks[0].clip_at(66)[0] == 22
    assert doc.redo() and doc.state.tracks[0].clip_at(47)[0] == 15
    assert doc.commit('Test', replace(doc.state, segments=(), second_track=None))
    assert doc.state.frame_markers == doc.state.marker_notes == ()


def test_indices_are_bounded_by_track_limit_and_do_not_own_undo_history():
    from model import MAX_MEDIA_TRACKS, segment_index
    import weakref
    segment_index.clear()
    try:
        base = tuple(Segment(str(i), 0, 3) for i in range(24))
        first = segment_index.get(base)
        assert segment_index.get(base) is first
        different = tuple(list(base))
        assert segment_index.get(different) is not first
        assert segment_index.get(base).ends[-1] == 72
        ref = weakref.ref(first)
        del first
        for length in range(1, 2 * MAX_MEDIA_TRACKS + 2):
            segments = base + (Segment('end', 0, length),)
            assert clip_at(segments, 71 + length)[2] is segments[-1]
        assert ref() is None
        current = weakref.ref(segment_index.get(segments))
        assert current() is not None
        segment_index.clear()
        assert current() is None
    finally:
        segment_index.clear()


def test_view_does_not_keep_indices_of_previous_projects(application):
    import weakref
    from model import segment_index
    t = Timeline()
    t.resize(640, 200)
    t.thumbnails.get = lambda *args, **kw: ()
    media = {'a': dict(name='Take', frames=30, fps=24)}
    previous = []
    try:
        for i in range(14):
            segment_index.clear()
            row = MediaTrack(TrackInfo('other-'+str(i)), tuple(Segment('a',0,4) for _ in range(16)))
            previous.append(weakref.ref(row.segments[0]))
            t.set_document(State((Segment('a',0,10),), second_track=row), media, 24)
            assert not t.grab().isNull()
        assert previous[-1]() is not None
        assert all(ref() is None for ref in previous[:-1])
    finally:
        segment_index.clear()
        t.close()


def test_scrub_mute_toggle_live_audio_and_duration(application, tmp_path, monkeypatch):
    fps = Fraction(24)
    samples = np.full((8000,2), 500, np.int16)
    samples.tofile(tmp_path/'a.pcm')
    (-samples).tofile(tmp_path/'b.pcm')
    media = {'a':dict(audio=str(tmp_path/'a.pcm'))}
    audio = (Segment('a', 0, 4),) * 32
    state = State((Segment('a', 0, 1),), audio_segments=audio, track_info=TrackInfo(audio_enabled=False))
    player = ScrubAudio()
    monkeypatch.setattr(player, '_create_sink', lambda: False)

    def scrub(state, index=0):
        player.request(state, media, fps, index)
        player.timer.stop()
        player.flush()
        return np.frombuffer(player.buffer.data, '<i2')

    try:
        assert not scrub(state).any() and not player.pcm.parts
        active = replace(state, track_info=TrackInfo())
        assert scrub(active).max() == 500
        previous = player.pcm
        assert scrub(active.at_position(5), 5).max() == 500 and player.pcm is previous
        media['a']['audio'] = str(tmp_path/'b.pcm')
        assert scrub(active, 5).min() == -500 and player.pcm is not previous
        changed = replace(active, segments=(Segment(None, 0, 200),))
        assert not scrub(changed, 199).any() and player.pcm.samples == 400000
        assert not scrub(state).any()
    finally:
        player.close()


def timeline_fixture(width, dense):
    timeline = Timeline()
    timeline.resize(width, 200)
    rng = Random(251)
    segments = tuple(Segment(None if i % 13 == 4 else 'a', 0, rng.randint(1, 12),
                             muted=i % 17 == 3, reversed=i % 7 == 1) for i in range(2000 if dense else 18))
    state = State(segments, track_info=TrackInfo(audio_expanded=True),
                  second_track=MediaTrack(TrackInfo('other', 'B'), (Segment('a', 0, 200),)),
                  selection=(1, 8), loop_range=(5, 14), frame_markers=(0, 12, 38),
                  marker_notes=((0, 20, 'start'),),
                  drawings=(DrawingKey(1,9,(Mark(),)),DrawingKey(25,36,())))
    timeline.wave={'a': np.array([0, .3, 1, .1, .2, .5], dtype=np.float32)}
    timeline.thumbnails.get=lambda *args, **kw: ()
    timeline.set_document(state, {'a':dict(name='Vérification', frames=200, fps=24)}, Fraction(24))
    timeline.hover_x = timeline.track_left() + 40
    timeline.hover_point = QPointF(timeline.hover_x, timeline.media_top() + 10)
    return timeline


@pytest.mark.parametrize('dense', [False, True])
def test_playhead_repaint_matches_full_frame(application, dense, monkeypatch):
    import timeline_skin
    timeline = timeline_fixture(1080, dense)
    try:
        timeline.show()
        application.processEvents()
        for zoom in (1, 3.75):
            timeline.zoom = zoom
            timeline.view_start = 0 if zoom == 1 else 2.5
            first = timeline.grab().toImage()
            n = timeline.state.length
            for frame in (1, 12, 38, n//5, n-1, n, 0):
                repaints = []
                timeline.update = lambda *args: repaints.append(QRegion(*args) if args else QRegion(timeline.rect()))
                timeline.set_playhead(timeline.state.at_position(frame))
                changes = QRegion()
                for area in repaints:
                    changes = changes.united(area)
                assert not changes.isEmpty() and changes != QRegion(timeline.rect())
                control = first.copy()
                origin = changes.boundingRect().topLeft()
                with monkeypatch.context() as patch:
                    patch.setattr(timeline_skin, 'media_windows', lambda t,r: [(t.view_start,t.view_start+t.span())])
                    timeline.render(control, origin, changes)
                timeline.render(first, origin, changes)
                assert first == control, (frame, zoom)
                expected = timeline.grab().toImage()
                # Qt can round antialiased edge pixels differently on a scaled, clipped surface.
                delta = np.abs(pixels(first).astype(np.int16) - pixels(expected))
                assert delta.max() <= (0 if timeline.devicePixelRatioF() == 1 else 1), (frame, zoom)
                first = expected
    finally:
        timeline.close()
