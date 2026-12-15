# SPDX-License-Identifier: GPL-3.0-only
from fractions import Fraction
import struct
from concurrent.futures import ThreadPoolExecutor

from model import RATE, SAMPLE_BYTES, Segment, TimelinePCM


def test_many_sources_open_lazily_and_close_on_eviction(tmp_path):
    sources={}
    clips=[]
    for i in range(320):
        path=tmp_path/f'{i}.s16'
        path.write_bytes(struct.pack('<hh',i,-i))
        sources[str(i)]=dict(audio=str(path))
        clips.append(Segment(str(i),0,1))
    pcm=TimelinePCM(clips,sources,Fraction(24))
    assert not pcm._files
    try:
        for i in range(len(clips)):
            assert pcm.read(i*2000,2)==struct.pack('<hhhh',i,-i,0,0)
            assert len(pcm._files)<=4
            if not i: first=next(iter(pcm._files.values()))
        assert first.closed
        assert pcm.read(2000,1)==struct.pack('<hh',1,-1)
        remaining=list(pcm._files.values())
    finally:
        pcm.close()
    assert all(stream.closed for stream in remaining)
    assert pcm.read(0,1)==bytes(4) and not pcm._files


def test_sparse_pcm_changes_visible_to_existing_reader(tmp_path):
    path=tmp_path/'pending.s16'
    with path.open('wb') as out:
        out.truncate(RATE*SAMPLE_BYTES)
    pcm=TimelinePCM([Segment('a',0,24)],{'a':dict(audio=str(path),audio_pending=True)},Fraction(24))
    try:
        assert pcm.read(0,10)==bytes(40)
        with path.open('r+b') as out:
            out.seek(4)
            out.write(struct.pack('<hhhh',500,-20,22,-999))
        assert pcm.read(1,2)==struct.pack('<hhhh',500,-20,22,-999)
    finally:
        pcm.close()


def test_seek_after_twenty_hours_without_integer_overflow(monkeypatch):
    length=20*3600
    key='long.s16'
    pcm=TimelinePCM([Segment('m',0,length*24)],{'m':dict(audio=key)},Fraction(24))
    def read(path,first,count):
        assert (path,first,count)==(key,length*RATE-3,3)
        return b'abcdefghijkl'
    monkeypatch.setattr(pcm,'_read_samples',read)
    assert pcm.read(pcm.samples-3,3)==b'abcdefghijkl'
    pcm.close()


def test_concurrent_reads_preserve_offsets(tmp_path):
    path=tmp_path/'shared.s16'
    samples=bytes(range(256))*750
    path.write_bytes(samples)
    pcm=TimelinePCM([Segment('m',0,24)],{'m':dict(audio=str(path))},Fraction(24))
    try:
        def verify(start):
            assert pcm.read(start,64)==samples[4*start:4*(start+64)]
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(verify,range(1,RATE-64,223)))
    finally:
        pcm.close()
