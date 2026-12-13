# SPDX-License-Identifier: GPL-3.0-only
import math
from dataclasses import replace
from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

import engine
from engine import PCMDevice, PLAYBACK_SPEEDS, Transport
from model import RATE, SAMPLE_BYTES, Segment, State, sample_at
from test_drawing import application, window


@pytest.fixture
def clock(monkeypatch):
    wall = [0.]
    monkeypatch.setattr(engine.time, 'perf_counter', lambda: wall[0])
    monkeypatch.setattr(engine, 'QMediaDevices', SimpleNamespace(
        defaultAudioOutput=lambda: SimpleNamespace(isNull=lambda: True)))
    return wall


def frame_audio(tmp_path, fps, frames):
    # Each video frame has a distinct level in each of the two channels.
    pcm = np.empty((sample_at(frames, fps), 2), dtype='<i2')
    for frame in range(frames):
        pcm[sample_at(frame, fps):sample_at(frame + 1, fps)] = (frame * 100, -frame * 100)
    path = tmp_path / 'frame-levels.pcm'
    path.write_bytes(pcm.tobytes())
    return {'a': {'audio': str(path)}}


@pytest.mark.parametrize('speed', PLAYBACK_SPEEDS)
def test_stereo_pcm_matches_video_clock_across_cuts_and_passes(tmp_path, clock, speed):
    fps = Fraction(30000, 1001)
    state = State((Segment('a', 0, 24),), position=5, selection=(3, 8),
                  selected_clips=(('track', 3, 8), ('track', 16, 20)))
    media = frame_audio(tmp_path, fps, 24)
    t = Transport()
    t.set_speed(speed)
    t.start(state, media, fps, 'count', 3)
    try:
        assert not t.has_audio_device
        chunks = []
        while not t.device.finished:
            chunks.append(t.device.readData(4 * 157))
        pcm = np.frombuffer(b''.join(chunks), dtype='<i2').reshape(-1, 2)
        frames = [5, 6, 7, *range(16, 20)] + [*range(3, 8), *range(16, 20)] * 2
        source_samples = 0
        for index, frame in enumerate(frames):
            duration = sample_at(frame + 1, fps) - sample_at(frame, fps)
            center = round((source_samples + duration / 2) / speed)
            clock[0] = center / RATE
            expected_pass = 1 if index < 7 else 2 if index < 16 else 3
            assert t.clock() == (frame, expected_pass, False)
            # Overlap-add blends nearby levels, especially at 4x. The gap
            # between the two selected pieces is 900 amplitude units.
            tolerance = 0 if speed == 1 else 60 if speed == 4 else 10
            np.testing.assert_allclose(pcm[center], (frame * 100, -frame * 100), rtol=0, atol=tolerance)
            source_samples += duration
        assert len(pcm) == math.ceil(source_samples / speed)
        clock[0] = (len(pcm) + 1) / RATE
        assert t.clock() == (19, 3, True)
    finally:
        t.stop()


def test_live_and_paused_changes_keep_subframe_and_loop_number(tmp_path, clock):
    state = State((Segment('a', 0, 40),), loop_range=(5, 17), position=11)
    t = Transport()
    t.start(state, frame_audio(tmp_path, 24, 40), 24, 'loop', 1)
    try:
        clock[0] = .3125
        assert t.clock() == (6, 2, False)
        t.set_speed(4.)
        assert t.clock() == (6, 2, False)
        assert t.device.start == 13000
        clock[0] += .03125
        assert t.clock() == (9, 2, False)
        t.hold()
        t.set_speed(.25)
        t.set_loop(False)
        clock[0] += 60
        assert t.suspended and t.passes == 2
        t.resume()
        assert t.clock() == (9, 2, False)
        assert t.device.start == 19000
        assert t.next_tick_ms == 84
        clock[0] += 1.26
        assert t.clock() == (16, 2, True)
    finally:
        t.stop()


def test_one_x_pcm_is_bit_exact_and_all_speeds_preserve_stereo_pitch(tmp_path, clock):
    state = State((Segment('a', 0, 24),))
    path = tmp_path / 'tone.pcm'
    frequencies = (220, 660)
    phases = 2 * np.pi * np.arange(RATE)[:, None] * frequencies / RATE
    tones = np.rint(20000 * np.sin(phases)).astype('<i2')
    path.write_bytes(tones.tobytes())
    t = Transport()
    try:
        for speed in PLAYBACK_SPEEDS:
            t.set_speed(speed)
            t.start(state, {'a': {'audio': str(path)}}, 24, 'once', 1)
            data = t.device.readData(RATE * 4 * 4)
            pcm = np.frombuffer(data, dtype='<i2').reshape(-1, 2)
            assert len(pcm) == RATE / speed
            if speed == 1:
                assert data == path.read_bytes()
            magnitude = abs(np.fft.rfft(pcm * np.hanning(len(pcm))[:, None], axis=0))
            peaks = np.argmax(magnitude, axis=0) * RATE / len(pcm)
            np.testing.assert_allclose(peaks, frequencies, rtol=0, atol=RATE / len(pcm))
    finally:
        t.stop()


class BufferPCM:
    def __init__(self, data):
        self.data = data

    def read(self, start, count):
        assert 0 <= start <= start + count <= len(self.data)
        return self.data[start:start+count].tobytes()


def test_quarter_speed_breath_stays_aperiodic_and_preserves_stereo_phase():
    # At quarter speed, copying the same noise several times produces an
    # audible pitched buzz. Independent breath has low recurrence at these lags.
    rng = np.random.default_rng(193)
    mono = rng.normal(0, 1200, RATE//2).round().astype('<i2')
    source = np.column_stack((mono, -mono))
    device = PCMDevice(BufferPCM(source), 0, 0, len(source), 1, speed=.25)
    try:
        output = np.frombuffer(device.readData(len(source)*4*SAMPLE_BYTES), '<i2').reshape(-1, 2)
    finally:
        device.close()
    assert len(output) == 4*len(source)
    np.testing.assert_array_equal(output[:, 1], -output[:, 0])
    sound = output[::2, 0].astype(float)
    peaks = []
    length = 384
    for pos in range(2400, len(sound) - length, 1440):
        frame = sound[pos:pos+length]
        past = sound[pos-2160:pos-408+length]
        energy = np.r_[0., np.cumsum(past*past)]
        norm = np.sqrt((frame @ frame) * (energy[length:] - energy[:-length]))
        peaks.append(np.max(np.correlate(past, frame) / np.maximum(norm, 1.)))
    assert np.median(peaks) < .4
    assert .8 < output[:, 0].std() / mono.std() < 1.2


def test_quarter_speed_limits_resynthesized_peaks_in_both_channels():
    # Bounded noise can produce a higher peak when its excitation is resynthesized.
    # The half-level channel also reveals independent clipping or gain changes.
    rng = np.random.default_rng(98)
    left = 2 * rng.integers(-11500, 11501, RATE//4, dtype='<i2')
    source = np.column_stack((left, -left//2))
    device = PCMDevice(BufferPCM(source), 0, 0, len(source), 1, speed=.25)
    try:
        output = np.frombuffer(device.readData(4*len(source)*SAMPLE_BYTES), '<i2').reshape(-1, 2)
    finally:
        device.close()
    assert len(output) == 4*len(source)
    peak = np.max(np.abs(output[:, 0].astype(int)))
    assert 32000 < peak <= 32766
    np.testing.assert_allclose(output[:, 0].astype(float), -2.*output[:, 1], atol=1.)
    assert .7 < output[:, 0].std() / left.std() < 1.15


def test_quarter_speed_preserves_notes_panned_into_separate_channels():
    time = np.arange(RATE) / RATE
    chords = ((164.81, 207.65, 246.94), (185., 233.08, 277.18))
    source = np.column_stack([sum(4200*np.sin(2*np.pi*note*time) for note in chord)
                              for chord in chords]).round().astype('<i2')
    device = PCMDevice(BufferPCM(source), 0, 0, len(source), 1, speed=.25)
    try:
        output = np.frombuffer(device.readData(4*RATE*SAMPLE_BYTES), '<i2').reshape(-1, 2)
    finally:
        device.close()
    center = output[RATE:-RATE]
    hz = np.fft.rfftfreq(len(center), d=1/RATE)
    for channel, chord in enumerate(chords):
        power = abs(np.fft.rfft(center[:, channel] * np.hanning(len(center))))**2
        notes = [power[abs(hz-note) < 6].sum() / power.sum() for note in chord]
        assert min(notes) > .25
        assert sum(notes) > .96


@pytest.mark.parametrize('speed', PLAYBACK_SPEEDS)
def test_short_pause_crossing_filter_block_stays_in_sync(speed):
    # Each side of the block boundary contains less than 5 ms of silence.
    # Together they delimit two different sounds.
    source = np.empty((4000, 2), dtype='<i2')
    source[:1908] = (12000, -7000)
    source[1908:2208] = 0
    source[2208:] = (-9000, 5000)
    offsets = [math.ceil(n / speed) for n in (1908, 2208, len(source))]
    results = []
    for request in (157, 8192):
        device = PCMDevice(BufferPCM(source), 0, 0, len(source), 1, speed=speed)
        try:
            chunks = []
            while not device.finished:
                chunk = device.readData(request * SAMPLE_BYTES)
                assert chunk
                chunks.append(chunk)
            results.append(b''.join(chunks))
        finally:
            device.close()
    assert results[0] == results[1]
    samples = np.frombuffer(results[0], '<i2').reshape(-1, 2)
    first, second, end = offsets
    assert len(samples) == end and not samples[first:second].any()
    np.testing.assert_allclose(samples[first - 1], (12000, -7000), rtol=.01)
    np.testing.assert_allclose(samples[second], (-9000, 5000), rtol=.01)


@pytest.mark.parametrize('speed', [.25, 4.])
@pytest.mark.parametrize('level', [0, 1000])
def test_first_request_has_bounded_lookahead_on_hour_long_interval(speed, level):
    class LongPCM:
        def read(self, start, count):
            assert start + count < RATE
            return np.full((count, 2), level, dtype='<i2').tobytes()

    device = PCMDevice(LongPCM(), 0, 0, 3600 * RATE, 1, speed=speed)
    try:
        assert len(device.readData(128 * SAMPLE_BYTES)) == 128 * SAMPLE_BYTES
        assert not device.finished
    finally:
        device.close()


def test_preview_speed_survives_scrub_and_preserves_project(window, tmp_path, clock, monkeypatch):
    w = window
    w.doc.media['a'].update(frame_audio(tmp_path, 24, 30)['a'])
    monkeypatch.setattr(w, 'request_frame', lambda: None)
    w.doc.state = replace(w.doc.state, position=4)
    signature = w.doc.signature()
    w.set_playback_speed(2.)
    assert not w.transport.running and w.doc.signature() == signature
    w.toggle_play()
    clock[0] += .125
    w.begin_scrub()
    assert w.doc.state.position == 10
    w.seek(21, audition=True)
    assert w.scrub_audio.pending[3] == 21
    w.end_scrub()
    assert w.transport.running and w.transport.stream_speed == 2.
    clock[0] += .125
    assert w.transport.clock() == (27, 1, False)
    w.pause()
