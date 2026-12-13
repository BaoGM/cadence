# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
import wave

import av
import numpy as np
import pytest

from drawing import DrawingKey, Mark
from export_selection import selected_export_ranges
from media import export_video, prepare_media
from model import MediaTrack, Segment, State, TrackInfo, sample_at
from test_drawing import application
from time_warp_render import ffv1


FPS = Fraction(30000, 1001)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    monkeypatch.setenv('CADENCE_CACHE', str(tmp_path / 'cache'))
    width, height = 80, 48
    yy, xx = np.indices((height, width))
    frames = [np.stack((xx + i*11, yy + i*8, xx + yy + i*3), axis=2).astype('uint8') for i in range(14)]
    source = tmp_path / 'pattern.nut'
    ffv1(source, frames, FPS, width, height)
    info = prepare_media(source, fps=FPS)
    samples = (np.arange(sample_at(14, FPS)) % 10000).astype('<i2')
    Path(info['audio']).write_bytes(np.column_stack((samples, -samples)).tobytes())
    return {info['id']:info}, info['id']


def decode_pngs(first):
    result = []
    for path in sorted(Path(first).parent.glob('*.png')):
        with av.open(str(path)) as image:
            result.append(next(image.decode(video=0)).to_ndarray(format='rgba'))
    return result


def test_union_is_bounded_and_empty_selection_is_rejected(tmp_path):
    state = State((Segment(None, 0, 10),), selection=(2, 4), selected_clips=(
        ('a', 8, 15), ('b', -5, 2), ('b', 1, 3), ('a', 3, 5), ('a', 4, 4)))
    assert selected_export_ranges(state) == ((0, 5), (8, 10))
    empty = replace(state, selection=None)
    assert selected_export_ranges(empty) == ()
    with pytest.raises(ValueError, match='Sélectionnez'):
        export_video(empty, {}, FPS, tmp_path / 'vide.wav', selection_only=True)


@pytest.mark.parametrize('onion', [None, (2, 2, .8)])
def test_selected_pngs_match_original_composite_at_each_frame(application, tmp_path, scene, onion):
    media, key = scene
    curve = ((2, 2, 'blend'), (6, 9.5, 'held'), (10, 10, 'held'))
    upper = Segment(key, 0, 12, reversed=True, warp=curve, placement=(.25, .25, .5, .5))
    lower = MediaTrack(TrackInfo('lower'), (Segment(key, 1, 14),), flip_v=True)
    brush = Mark(points=((.28, .3, 1.),), color='#ff0080', size=.3)
    state = State((upper,), second_track=lower, exposure=.4, flip_h=True, gamma=-.8,
                  drawings=(DrawingKey(1, 5, (brush,)), DrawingKey(8, 10, (brush,))),
                  selection=(3, 5), selected_clips=(('lower', 10, 13), ('media-1', 3, 5)))
    all_frames = decode_pngs(export_video(state, media, FPS, tmp_path / 'whole.png', onion=onion))
    part = decode_pngs(export_video(state, media, FPS, tmp_path / 'selected.png', onion=onion, selection_only=True))
    assert len(all_frames) == 13 and len(part) == 5
    for frame, expected in zip(part, (3, 4, 10, 11, 12)):
        np.testing.assert_array_equal(frame, all_frames[expected])


def test_selection_audio_matches_original_mix_and_ignores_offline_audio(tmp_path, scene):
    media, key = scene
    lower = MediaTrack(TrackInfo('lower'), (), (Segment(key, 2, 14, reversed=True),))
    state = State((Segment(None, 0, 13),), audio_segments=(Segment(None, 0, 1), Segment(key, 2, 14)),
                  second_track=lower, selection=(1, 2), selected_clips=(('lower', 1, 2), ('media-1', 10, 12)))
    full_path = export_video(state, media, FPS, tmp_path / 'whole.wav')
    with wave.open(full_path) as audio:
        original = np.frombuffer(audio.readframes(audio.getnframes()), '<i2').reshape(-1, 2)
    offline = dict(media[key], path=str(tmp_path / 'missing.wav'), audio=str(tmp_path / 'missing.s16'))
    state = replace(state, audio_segments=state.audio_segments + (Segment('offline', 0, 1),))
    result = export_video(state, dict(media, offline=offline), FPS, tmp_path / 'selected.wav', selection_only=True)
    with wave.open(result) as audio:
        assert audio.getnframes() == sample_at(3, FPS)
        actual = np.frombuffer(audio.readframes(audio.getnframes()), '<i2').reshape(-1, 2)
    for start, end, at in ((1, 2, 0), (10, 12, 1)):
        part = actual[sample_at(at, FPS):sample_at(at + end - start, FPS)]
        expected = original[sample_at(start, FPS):sample_at(end, FPS)]
        common = min(len(part), len(expected))
        np.testing.assert_array_equal(part[:common], expected[:common])
        if len(part) > len(expected):
            np.testing.assert_array_equal(part[-1], expected[-1])


@pytest.mark.parametrize('extension', ['gif', 'mp4', 'mov', 'mp3'])
def test_single_frame_selection_in_each_container(scene, tmp_path, extension):
    media, key = scene
    state = State((Segment(key, 0, 13),), selection=(8, 9))
    result = export_video(state, media, FPS, tmp_path / ('one.' + extension), selection_only=True)
    with av.open(result) as movie:
        if extension == 'mp3':
            assert sum(frame.samples for frame in movie.decode(audio=0)) == sample_at(1, FPS)
        else:
            assert len(list(movie.decode(video=0))) == 1


@pytest.mark.parametrize('extension', ['gif', 'mp4'])
def test_isolated_single_frames_keep_their_order_and_cadence(scene, tmp_path, extension):
    media, key = scene
    state = State((Segment(key, 0, 13),), selection=(2, 3),
                  selected_clips=tuple(('media-1', i, i+1) for i in (2, 6, 11)))
    result = export_video(state, media, FPS, tmp_path / ('joined.' + extension), selection_only=True)
    with av.open(result) as movie:
        frames = list(movie.decode(video=0))
        assert len(frames) == 3
        assert [float(f.time) for f in frames] == pytest.approx([0, 1/FPS, 2/FPS], abs=.009)
        red = [int(f.to_ndarray(format='rgb24')[18, 30, 0]) for f in frames]
        assert red == pytest.approx([52, 96, 151], abs=12)


@pytest.mark.parametrize('profile', ['tga', 'exr', 'prores-4444'])
def test_drawings_only_preserves_ghost_outside_selection_and_canvas(application, scene, tmp_path, profile):
    media, key = scene
    missing = dict(media[key], path=str(tmp_path / 'offline.mov'), width=96, height=64)
    brush = Mark(points=((.25, .5, 1.),), color='#ff0080', size=.3)
    state = State((Segment('offline', 0, 4), Segment(key, 0, 8)), flip_h=True,
                  drawings=(DrawingKey(10, 11, (brush,)),), selection=(9, 10))
    extension = '.mov' if profile == 'prores-4444' else '.' + profile
    output = export_video(state, dict(media, offline=missing), FPS, tmp_path / ('ghost' + extension),
                          selection_only=True, drawings_only=True, profile=profile, first_frame=208,
                          onion=(0, 2, .75))
    with av.open(output) as container:
        assert not container.streams.audio
        frames = list(container.decode(video=0))
        assert len(frames) == 1 and (frames[0].width, frames[0].height) == (96, 64)
        rgba = frames[0].to_ndarray(format='rgba')
        assert rgba[32, 24, 3] < 4 and 110 < rgba[32, 72, 3] < 145
    if profile != 'prores-4444':
        assert Path(output).name == 'ghost.0208' + extension
