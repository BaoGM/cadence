# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import asdict, replace

import numpy as np

from composite_media import LayerFrame, canvas_size, frame_layers
from model import MediaTrack, Segment, State, TrackInfo, clip_at, slice_segments


def test_track_cache_is_local_to_one_edit_and_excluded_from_data():
    state = State((Segment('a', 0, 3),), audio_segments=(Segment('a', 0, 9),))
    data = asdict(state)
    assert state.tracks is state.tracks
    assert state.length == 9 and asdict(state) == data
    edited = replace(state, segments=(Segment('b', 0, 12),), flip_h=True)
    assert edited.tracks[0].flip_h and edited.length == 12
    assert state.tracks[0].segments[0].media == 'a' and not state.tracks[0].flip_h


def test_slice_reuses_full_immutable_clips_and_trims_reversed_edges():
    left = Segment('a', 10, 14, reversed=True)
    gap = Segment(None, 0, 2)
    right = Segment('b', 20, 25, reversed=True, cut_before=True)
    segments = (left, gap, right)
    clipped = slice_segments(segments, 1, 9)
    assert clipped == (replace(left, end=13), gap, replace(right, start=22))
    assert clipped[1] is gap
    assert slice_segments(segments, -3, 17) == segments
    assert slice_segments(segments, 4, 4) == slice_segments(segments, 9, 2) == ()
    assert clip_at(segments, -1) is None and clip_at(segments, 11) is None
    assert clip_at(segments, 4) == (1, 4, gap)
    assert clip_at(segments, 6) == (2, 6, right)


def test_canvas_uses_first_visible_source_order_and_tracks_library_changes():
    media = {
        'unused': dict(width=30, height=30),
        'sound': dict(has_video=False),
        'a': dict(width=40, height=20),
        'b': dict(width=60, height=50, has_alpha=True),
    }
    empty = State((Segment(None, 0, 1), Segment('sound', 0, 2)))
    assert canvas_size(empty, media) == (1280, 720)
    state = replace(empty, segments=empty.segments + (Segment('b', 8, 12, reversed=True), Segment('a', 0, 2)))
    assert canvas_size(state, media) == (60, 50)
    other = MediaTrack(TrackInfo('other'), (Segment('a', 0, 5, muted=True),))
    layered = replace(state, second_track=other)
    assert canvas_size(layered, media) == (40, 20)
    assert frame_layers(layered, media, 0) == frame_layers(layered, media, 9) == []
    assert frame_layers(layered, media, 3, {'other'}) == []
    layer, = frame_layers(layered, media, 3)
    assert layer[2]['read_alpha'] and 'read_alpha' not in media['b'] and layer[3] == 11
    del media['a']
    assert canvas_size(layered, media) == (60, 50)


def test_uncropped_layer_matches_full_pixel_crop_with_transparency_and_flipping():
    track = MediaTrack(TrackInfo(), flip_v=True)
    clip = Segment('a', 0, 1, rotation=14)
    pixels = np.arange(11 * 17 * 4, dtype=np.uint8).reshape(11, 17, 4)

    def render(segment):
        return LayerFrame(((track, segment, pixels),), (17, 11)).compose()

    expected = render(replace(clip, crop=(0., 0., .999, .999)))
    assert expected.any() and np.array_equal(render(clip), expected)
