# SPDX-License-Identifier: GPL-3.0-only
import json,logging,subprocess,tempfile,threading,time,weakref
from pathlib import Path
from fractions import Fraction
from model import RATE,sample_at
from media_inputs import local_input_args
from project_io import read_object, write_json_chunks

_locks=weakref.WeakValueDictionary()
_guard=threading.Lock()
MANIFEST_BYTES=1024*1024


def create_audio_file(path,size):
    with Path(path).open('wb') as out:
        import os
        if os.name=='nt':
            import ctypes,msvcrt
            returned=ctypes.c_ulong()
            ctypes.windll.kernel32.DeviceIoControl(ctypes.c_void_p(msvcrt.get_osfhandle(out.fileno())),0x900c4,None,0,None,0,ctypes.byref(returned),None)
        out.truncate(size)


def write_manifest(data):
    path=Path(data['audio']).with_name('media.json')
    chunks=json.JSONEncoder(ensure_ascii=False,indent=2).iterencode(dict(data,id=path.parent.name))
    write_json_chunks(path,chunks,MANIFEST_BYTES,'Fichier trop volumineux.')


def decode_standalone(data,expected,progress,cancel):
    """Stream standalone tracks through the bundled decoder without a process per clip."""
    from itertools import chain
    import av
    from media import Cancelled
    from media_inputs import open_local_media
    count=0
    reported=time.monotonic()
    with open_local_media(data['path']) as source, open(data['audio'],'r+b',buffering=262144) as output:
        resampler=av.AudioResampler(format='s16',layout='stereo',rate=RATE)
        for frame in chain(source.decode(audio=0),[None]):
            if cancel.is_set(): raise Cancelled()
            if frame is not None: frame.pts=None
            for block in resampler.resample(frame):
                # The last plane may have additional alignment bytes.
                chunk=memoryview(block.planes[0])[:min(block.samples*4,expected-count)]
                count+=output.write(chunk)
            if count>=expected: break
            now=time.monotonic()
            if now-reported>=.2:
                reported=now
                progress(count/expected,'Préparation de l’audio')
        if not count: raise ValueError('Aucun échantillon audio décodable dans ce fichier.')
        if expected-count>max(RATE*4,expected//1000):
            raise ValueError('Durée audio décodée incorrecte.')
        # Clear any stale tail left by an interrupted preparation of the same cache.
        while count<expected:
            if cancel.is_set(): raise Cancelled()
            count+=output.write(bytes(min(expected-count,65536)))


def prepare_audio(data,progress=None,cancel=None):
    from media import ffmpeg,Cancelled,ensure_waveform
    from cadence_change import audio_filter
    progress=progress or (lambda value,message:None)
    cancel=cancel or threading.Event()
    path=Path(data['audio']); expected=sample_at(data['frames'],Fraction(data['fps']))*4
    progress(0.,'Préparation de l’audio synchronisé')
    from PySide6.QtCore import QLockFile
    file_lock=QLockFile(str(path.with_name('audio.lock')))
    with _guard: lock=_locks.setdefault(str(path),threading.Lock())
    while not lock.acquire(timeout=.1):
        if cancel.is_set(): raise Cancelled()
    try:
        while not file_lock.tryLock(100):
            if cancel.is_set(): raise Cancelled()
            if file_lock.error()!=QLockFile.LockError.LockFailedError: raise OSError('Verrouillage du cache audio impossible.')
        if cancel.is_set(): raise Cancelled()
        try:
            cached=read_object(path.with_name('media.json'),MANIFEST_BYTES)
            waveform=path.with_name('waveform-v1.npy')
            if (cached.get('audio_pending') is False and cached.get('audio')==str(path)
                    and cached.get('waveform')==str(waveform) and waveform.is_file()
                    and path.stat().st_size==expected):
                return dict(data,audio_pending=False,waveform=str(waveform))
        except (OSError,ValueError,KeyError): pass
        started=time.perf_counter(); samples=expected//4
        import shutil
        if data.get('has_video') is False and shutil.disk_usage(path.parent).free < expected:
            raise OSError('Espace disque insuffisant pour le cache audio.')
        if data.get('has_video') is False and not data.get('cadence') and samples<=RATE*120:
            decode_standalone(data,expected,progress,cancel)
        else:
            af=f'asetpts=PTS-{data.get("video_start",0):.12f}/TB,aresample={RATE}:async=1:first_pts=0'+audio_filter(data.get('cadence'))+f',apad,atrim=end_sample={samples}'
            if data.get('has_video') is False:
                # Standalone audio starts at its first sample, even for non-zero container timestamps.
                af=f'aresample={RATE},apad,atrim=end_sample={samples}'
            args=[ffmpeg(),'-hide_banner','-loglevel','error','-nostdin','-copyts','-i',data['path'],'-map','0:a:0','-vn','-af',af,'-ar',str(RATE),'-ac','2','-c:a','pcm_s16le','-f','s16le','pipe:1']
            with tempfile.TemporaryFile(mode='w+b') as errors:
                proc=subprocess.Popen(local_input_args(args),stdout=subprocess.PIPE,stderr=errors,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                stopped=threading.Event()
                def watch():
                    while not stopped.wait(.1):
                        if cancel.is_set():
                            try: proc.kill()
                            except OSError: pass
                            return
                watcher=threading.Thread(target=watch,daemon=True); watcher.start()
                count=0; reported=0.
                try:
                    # Keep the mapped file size stable while playback reads the decoded prefix.
                    with path.open('r+b',buffering=0) as out:
                        while True:
                            chunk=proc.stdout.read(65536)
                            if cancel.is_set(): raise Cancelled()
                            if not chunk: break
                            if count+len(chunk)>expected: raise ValueError('Durée audio décodée incorrecte.')
                            if out.write(chunk)!=len(chunk): raise OSError('Durée audio décodée incorrecte.')
                            count+=len(chunk)
                            now=time.monotonic()
                            if now-reported>=.2:
                                reported=now; progress(count/expected,'Préparation de l’audio synchronisé')
                    code=proc.wait()
                    if cancel.is_set(): raise Cancelled()
                    if code:
                        errors.seek(max(0,errors.seek(0,2)-16000)); raise RuntimeError(errors.read().decode('utf-8',errors='replace')[-3500:] or f'FFmpeg : erreur {code}')
                    if count!=expected: raise ValueError('Durée audio décodée incorrecte.')
                finally:
                    stopped.set()
                    if proc.poll() is None: proc.kill(); proc.wait()
                    proc.stdout.close(); watcher.join()
        result=dict(data,audio_pending=False)
        ensure_waveform(result,cancel); write_manifest(result)
        logging.info('Media audio %.3fs, samples=%s: %s',time.perf_counter()-started,samples,data['path'])
        progress(1.,'Audio prêt')
        return result
    finally:
        if file_lock.isLocked(): file_lock.unlock()
        lock.release()
