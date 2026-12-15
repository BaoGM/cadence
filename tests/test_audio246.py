# SPDX-License-Identifier: GPL-3.0-only
from fractions import Fraction
from pathlib import Path
import math
import threading
import numpy as np
import pytest
from test_drawing import application, window
from audio_prepare import prepare_audio
from media import Cancelled, prepare_batch, prepare_media, probe, run_ffmpeg, waveform_peaks
from model import Document, RATE, sample_at


@pytest.mark.parametrize('ext', ['flac','m4a','aac'])
def test_covered_audio_and_adts(tmp_path, monkeypatch, ext):
    path = tmp_path / ('piste.' + ext)
    tone = ['-f','lavfi','-i','sine=frequency=437:duration=2.53:sample_rate=48000']
    if ext!='aac':
        cover = tmp_path/'art.jpg'
        run_ffmpeg(['-f','lavfi','-i','color=blue:s=64x64','-frames:v','1',str(cover)])
        tone += ['-i',str(cover),'-map','0:a','-map','1:v','-c:v','copy','-disposition:v','attached_pic']
    run_ffmpeg(tone+[str(path)])
    info = probe(path)
    assert info['has_audio'] and not info['has_video']
    monkeypatch.setenv('CADENCE_CACHE',str(tmp_path/'cache'))
    items = prepare_batch([path,path],defer_audio=True)
    item = items[0]
    assert item['id']==items[1]['id'] and item['audio_pending']
    assert item['fps']=='24' and not item['has_video']
    if ext=='aac':
        import av
        with av.open(str(path)) as container:
            count=sum(f.samples for f in container.decode(audio=0))
        assert item['frames']==math.ceil(Fraction(count*24,RATE))
    cancel=threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        prepare_audio(item,cancel=cancel)
    ready = prepare_audio(item)
    assert not ready['audio_pending'] and np.load(ready['waveform']).max()>0
    assert Path(ready['audio']).stat().st_size==sample_at(item['frames'],Fraction(24))*4
    cached=prepare_media(path,defer_audio=True)
    assert not cached['audio_pending'] and cached['id']==item['id']
    monkeypatch.setenv('CADENCE_CACHE',str(tmp_path/'compare'))
    reference=prepare_media(path)
    pcm=Path(ready['audio']).read_bytes()
    original=Path(reference['audio']).read_bytes()
    assert pcm[:min(len(pcm),len(original))]==original[:min(len(pcm),len(original))]


def test_waveform_crosses_blocks(tmp_path):
    path=tmp_path/'samples.s16'
    data=np.zeros(1100007,np.int16)
    data[[11,524287,524288,1048576,-1]]=[-100,-32768,32767,233,128]
    data.tofile(path)
    for count in (1,6000):
        step=math.ceil(len(data)/count)
        expected=np.maximum.reduceat(np.abs(data.astype(np.int32)),np.arange(0,len(data),step))/32768
        assert np.array_equal(waveform_peaks(path,count),expected)
    event=threading.Event()
    event.set()
    with pytest.raises(Cancelled): waveform_peaks(path,cancel=event)


def test_audio_priority_and_cancel_play(window, monkeypatch):
    from test_references1100 import media
    items=[dict(media(key),has_video=False,has_audio=True,audio_pending=True,audio=key) for key in 'abc']
    doc=Document()
    doc.append_media(items)
    w=window
    monkeypatch.setattr(w.audio_jobs,'start_next',lambda:None)
    w.install_doc(doc)
    w.seek(49)
    assert w.audio_jobs.priority=='c'
    w.toggle_play()
    assert w.waiting_for_audio[1]=='c' and not w.transport.running
    w.toggle_play()
    assert w.waiting_for_audio is None
    w.toggle_play()
    w.seek(25)
    assert not w.waiting_for_audio and w.audio_jobs.priority=='b'
    w.toggle_play()
    assert w.waiting_for_audio[1]=='b'
    started=[]
    monkeypatch.setattr(w.transport,'has_audio_device',True,raising=False)
    monkeypatch.setattr(w.transport,'start',lambda state,*args:started.append(state.position))
    w.audio_jobs.pending.pop('b')
    peaks=Path(w.doc.media['b']['audio']).name
    from preferences import preference_path
    waveform=preference_path().with_name(peaks+'.npy')
    np.save(waveform,np.ones(1,np.float32))
    w.prepared_audio(dict(audio='b',waveform=str(waveform)))
    assert started==[25] and not w.waiting_for_audio
    w.audio_jobs.pending.clear()


def test_io_error_does_not_escape_audio_callback(application):
    from engine import PCMDevice
    class Missing:
        def read(self,*args): raise OSError('missing')
    device=PCMDevice(Missing(),0,0,100,1)
    assert device.readData(40)==b'' and device.finished and device.io_error=='missing'
    device.close()
