# SPDX-License-Identifier: GPL-3.0-only
from time import perf_counter

import numpy as np
import pytest
from model import Document
from test_drawing import application, window
from timeline_skin import ruler_ticks


@pytest.mark.parametrize('count,seconds,rate', [(300, 600, 24), (1, 24 * 3600, 24), (1, 72 * 3600, 240)])
def test_long_audio_timeline(window, application, tmp_path, count, seconds, rate):
    started = perf_counter()
    doc = Document(rate)
    frames = seconds * rate
    peaks = tmp_path / 'peaks.npy'
    np.save(peaks, np.linspace(0, 1, 6000, dtype=np.float32))
    items = []
    for i in range(count):
        name = f"clip-{i}." + ('flac','m4a','aac')[i % 3]
        items.append(dict(id=str(i), path=str(tmp_path / name), name=name, fps=str(rate),
                          frames=frames, width=1280, height=720, has_video=False,
                          has_audio=True, waveform=str(peaks), audio=str(tmp_path / f"{i}.s16")))
    doc.append_media(items)
    doc.expand_track_audio(doc.active_track_id, True)
    window.install_doc(doc)
    application.processEvents()
    timeline = window.timeline
    print('installed', count, seconds, rate, perf_counter()-started, flush=True)
    assert window.media_list.count() == count
    assert len(timeline.wave) == count
    length = frames * count
    assert timeline.state.length == length
    for simple, units in ((False, 'frames'), (True, 'seconds')):
        window.workspaces.set_timeline_simple(simple)
        timeline.set_units(units)
        for zoom in (1, length / 2):
            timeline.zoom = zoom
            timeline.clamp_view()
            for position in (0, length // 2, length - 1):
                window.seek(position)
                application.processEvents()
                assert len(list(ruler_ticks(timeline))) < 1000
                assert timeline.view_start <= position <= timeline.view_start + timeline.span()
                assert not timeline.grab().isNull()
                x = timeline.x_for(position)
                assert abs(timeline.frame_for(x)-position) <= 1
    window.workspaces.set_timeline_simple(False)
    timeline.set_units('frames')
    print('rendered', count, seconds, rate, perf_counter()-started, flush=True)
