# SPDX-License-Identifier: GPL-3.0-only
from fractions import Fraction
from types import SimpleNamespace

import pytest

import engine
from engine import PlaybackSlices, Transport
from model import RATE, sample_at


@pytest.fixture
def playback(monkeypatch):
    wall = [0.]
    device = SimpleNamespace(elapsed=0., mode='ActiveState')
    device.processedUSecs = lambda: round(device.elapsed * 1_000_000)
    device.state = lambda: SimpleNamespace(name=device.mode)
    device.deleteLater = lambda: None
    device.suspend = lambda: None
    device.resume = lambda: None
    monkeypatch.setattr(engine.time, 'perf_counter', lambda: wall[0])
    player = Transport()
    player.started = player.last_elapsed = 0.
    player.a, player.b, player.start_frame = 0, 60, 0
    player.fps, player.passes = Fraction(60), 1
    player.device = SimpleNamespace(a=0, b=RATE, start=0, finished=False)
    player.running, player.audio_buffer, player.sink = True, .1, device
    return player, wall, device


def test_sixty_frames_progress_between_audio_blocks(playback):
    player, wall, device = playback
    deadlines = []
    for frame in range(60):
        device.elapsed = min(1., round(wall[0] * 25) / 25 + .04)
        assert player.clock() == (frame, 1, False)
        deadlines.append(player.next_tick_ms)
        wall[0] += player.next_tick_ms / 1000
    assert set(deadlines) == {16, 17}
    assert player.clock() == (59, 1, True)


def test_audio_clock_bounds_pause_and_lost_output(playback):
    player, wall, device = playback
    wall[0] = .42
    assert player.elapsed() == pytest.approx(.1)
    player.hold()
    wall[0] += 5
    player.resume()
    assert player.elapsed() == pytest.approx(.1)
    device.elapsed = .7
    assert player.elapsed() == pytest.approx(.6)
    device.mode = 'StoppedState'
    wall[0] += .05
    assert player.elapsed() == pytest.approx(.65)
    assert player.sink is None


def test_fractional_clock_wakes_at_disjoint_cut_and_loop(playback):
    player, wall, _ = playback
    player.sink = None
    player.fps = Fraction(30000, 1001)
    ranges = [(5, 9), (24, 28)]
    player.slices = PlaybackSlices(None, ranges, player.fps)
    player.a, player.b, player.start_frame, player.passes = 5, 28, 5, 2
    player.device.b = player.slices.samples
    boundary = sample_at(9, player.fps) - sample_at(5, player.fps)
    for sample, expected in [(boundary-1, (8, 1, False)), (boundary, (24, 1, False)),
                             (player.device.b-1, (27, 1, False)), (player.device.b, (5, 2, False))]:
        wall[0] = (sample + .1) / RATE
        assert player.clock() == expected
        if sample in (boundary-1, player.device.b-1):
            assert player.next_tick_ms == 1


def test_last_image_waits_for_remaining_audio(playback):
    player, wall, device = playback
    wall[0], device.elapsed = 1.01, .96
    assert player.clock() == (59, 1, False)
    player.device.finished = True
    device.mode = 'IdleState'
    assert player.clock() == (59, 1, True)
