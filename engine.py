# SPDX-License-Identifier: GPL-3.0-only
"""Qt audio transport and latest-request-wins preview decoding."""
import threading, time, logging, math
from itertools import count
from diagnostics import trace
from PySide6.QtCore import QThread, Signal, QIODevice
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
from model import RATE, SAMPLE_BYTES, sample_at, TimelinePCM
from media import PreviewReader, Cancelled, DecodeSuperseded, frame_cache_key

def preview_source(media):
    return media.get('proxy') or media.get('path') or media.get('id') or id(media)

class Task(QThread):
    _sequence = count(1)
    progress = Signal(float,str)
    result = Signal(object)
    failed = Signal(str)
    cancelled = Signal()
    def __init__(self,fn=None,parent=None):
        super().__init__()
        self.fn=fn
        self.label='Media'
        self.cancel=threading.Event()
        if parent is not None:
            self.setParent(parent)
    def start_work(self,fn,label='Media'):
        self.cancel=threading.Event()
        self.fn=fn
        self.label=label
        self.start()
    def run(self):
        number = next(self._sequence)
        start = time.monotonic()
        phase = None
        def progress(value, message):
            nonlocal phase
            phase = message
            self.progress.emit(value, message)
        logging.info('Task %d started: %s',number,self.label)
        outcome = 'cancelled'
        try:
            value=self.fn(progress,self.cancel)
            if self.cancel.is_set(): self.cancelled.emit()
            else:
                outcome='completed'
                self.result.emit(value)
        except Cancelled: self.cancelled.emit()
        except Exception as e:
            outcome='failed'
            logging.exception('Task %d error: %s',number,self.label)
            self.failed.emit(str(e).strip() or type(e).__name__)
        finally:
            logging.info('Task %d %s: %s elapsed=%.3fs last_phase=%r',number,outcome,self.label,time.monotonic()-start,phase)
            self.fn=None

class Decoder(QThread):
    ready=Signal(int,object)
    failed=Signal(int,str)
    def __init__(self,parent=None,*,warm_codecs=False):
        super().__init__(parent); self.cache=getattr(parent,'frame_cache',None); self.condition=threading.Condition(); self.requested=None; self.prefetch=[]; self.stopping=False; self.generation=0; self.last_target=None; self.backwards=False
        self.warm_codecs=warm_codecs
        self.release_pending=False
    def release_sources(self):
        with self.condition:
            self.generation+=1
            self.requested=None
            self.prefetch.clear()
            self.last_target=None
            self.backwards=False
            self.release_pending=True
            self.condition.notify()
    def request(self,token,media,index,ahead=()):
        cached=self.cache.get(frame_cache_key(media,index)) if self.cache is not None and 'proxy' in media else None
        with self.condition:
            self.generation+=1
            self.requested=(token,media,index) if cached is None else None
            source=preview_source(media)
            if self.last_target is None or self.last_target[0]!=source: self.backwards=False
            elif index!=self.last_target[1]: self.backwards=index<self.last_target[1]
            self.last_target=(source,index)
            same=[entry for entry in ahead if preview_source(entry[0])==source and (entry[1]<index if self.backwards else entry[1]>index)]
            other=[entry for entry in ahead if preview_source(entry[0])!=source]
            same.sort(key=lambda item:abs(item[1]-index))
            self.prefetch=same+other; self.condition.notify()
        if cached is not None: self.ready.emit(token,cached)
    def request_layers(self,token,layers,size):
        with self.condition:
            self.generation+=1
            self.requested=(token,None,(layers,size))
            self.prefetch=[]; self.condition.notify()
    def run(self):
        if self.warm_codecs:
            # Load the FFmpeg bindings on the decoder thread while Qt builds the window.
            try:
                import av
            except (ImportError,OSError) as error:
                logging.warning('Preview codec warm-up: %s',error)
        reader=PreviewReader(cache=self.cache,retain_decoded=True) if self.cache is not None else PreviewReader(retain_decoded=True)
        try:
            while True:
                with self.condition:
                    while self.requested is None and not self.prefetch and not self.release_pending and not self.stopping: self.condition.wait()
                    if self.stopping: break
                    release=self.release_pending
                    if release:
                        self.release_pending=False
                    elif self.requested is not None:
                        token,media,index=self.requested; self.requested=None
                    else:
                        media,index=self.prefetch.pop(0); token=None
                    generation=self.generation
                if release:
                    reader.close()
                    continue
                try:
                    cancel=lambda:self.stopping or generation!=self.generation
                    if media is None:
                        from composite_media import decode_layers
                        arr=decode_layers(reader,*index,cancel)
                    else: arr=reader.read(media,index,cancel)
                    if token is not None: self.ready.emit(token,arr)
                except DecodeSuperseded: continue
                except Exception as e:
                    logging.exception('Frame decoding failed at %s in %s',index,(media or {}).get('path','media tracks'))
                    if token is not None: self.failed.emit(token,str(e).strip() or type(e).__name__)
        finally: reader.close()
    def stop(self):
        with self.condition:
            self.stopping=True; self.condition.notify()
        self.wait()

PLAYBACK_SPEEDS = (.25, .5, 1., 1.5, 2., 4.)


class PCMDevice(QIODevice):
    def __init__(self,pcm,start,a,b,passes,parent=None,*,speed=1.,first_pass=1):
        super().__init__(parent)
        self.pcm=pcm; self.start=start; self.a=a; self.b=b; self.passes=passes
        self.position=start; self.pass_number=first_pass; self.total_read=0
        self.speed=speed; self.tempo=None
        self.finished=False; self.io_error=None
        self.open(QIODevice.OpenModeFlag.ReadOnly)
    def isSequential(self): return True
    def atEnd(self): return self.finished
    def bytesAvailable(self): return (0 if self.finished else 65536)+super().bytesAvailable()
    def readData(self,maxlen):
        # Never propagate a missing or disconnected cache through the Qt audio callback.
        try:
            return self.read_pcm(maxlen)
        except OSError as error:
            self.io_error=str(error)
            self.finished=True
            logging.exception('Playback cache read failed')
            return b''
    def read_pcm(self,maxlen):
        remaining=maxlen//SAMPLE_BYTES
        chunks=[]
        while remaining>0 and not self.finished:
            end=self.b
            if self.speed!=1 and self.position<end:
                if self.tempo is None:
                    from preview_tempo import TempoStream
                    if isinstance(self.pcm,PlaybackSlices):
                        end=self.pcm.part_end(self.position)
                    self.tempo=TempoStream(self.pcm,self.position,end,self.speed)
                end=self.tempo.end
            n=min(remaining,max(0,math.ceil((end-self.position)/self.speed)))
            if n:
                if self.tempo:
                    chunk=self.tempo.read(n)
                    end=self.tempo.end
                    n=len(chunk)//SAMPLE_BYTES
                else:
                    chunk=self.pcm.read(int(self.position),n)
                chunks.append(chunk)
                self.position+=n*self.speed; self.total_read+=n; remaining-=n
            if self.position>=end:
                self.tempo=None
            if self.position>=self.b:
                if self.passes and self.pass_number>=self.passes: self.finished=True
                else: self.position=self.a+(self.position-self.b); self.pass_number+=1
        return b''.join(chunks)

    def writeData(self,data): return -1

def frame_timing(samples, fps):
    frame=int(samples*float(fps)/RATE)
    boundary=sample_at(frame+1,fps)
    if samples>=boundary:
        frame+=1
        boundary=sample_at(frame+1,fps)
    return frame,boundary-samples


class PlaybackSlices:
    def __init__(self,pcm,ranges,fps):
        self.pcm=pcm; self.fps=fps; self.parts=[]; self.samples=0
        for a,b in ranges:
            start=sample_at(a,fps)
            count=sample_at(b,fps)-start
            self.parts.append((self.samples,self.samples+count,start,a,b))
            self.samples+=count

    def offset(self,frame):
        for first,last,start,a,b in self.parts:
            if a<=frame<b: return first+sample_at(frame,self.fps)-start
        return 0

    def frame_timing(self,sample):
        for first,last,start,a,b in self.parts:
            if sample<last:
                frame,remaining=frame_timing(start+sample-first,self.fps)
                return min(b-1,frame),min(last-sample,remaining)
        return self.parts[-1][4]-1,1

    def frame(self,sample):
        return self.frame_timing(sample)[0]

    def part_end(self,sample):
        return next(last for first,last,*_ in self.parts if sample<last)

    def read(self,start,count):
        chunks=[]
        for first,last,source,a,b in self.parts:
            low=max(start,first); high=min(start+count,last)
            if high>low: chunks.append(self.pcm.read(source+low-first,high-low))
        return b''.join(chunks)


class Transport:
    def __init__(self,parent=None):
        self.slices=None
        self.next_tick_ms=1
        self.speed=self.stream_speed=1.
        self.first_pass=1
        self.parent=parent; self.sink=None; self.device=None; self.pcm=None; self.running=False; self.suspended=False; self.volume=.8
    def start(self,state,media,fps,mode,passes):
        self.stop()
        a,b=state.selection or state.loop_range or (0,state.length)
        if b<=a: return
        self.a,self.b,self.fps=a,b,fps
        self.start_frame=state.position if a<=state.position<b else a
        self.passes=0 if mode=='loop' else (passes if mode=='count' else 1)
        from composite_media import MixedPCM
        self.pcm=MixedPCM(state,media,fps)
        ranges=state.selection_ranges()
        self.slices=PlaybackSlices(self.pcm,ranges,fps) if len(ranges)>1 else None
        if self.slices:
            self.a,self.b=ranges[0][0],ranges[-1][1]
            start=self.slices.offset(state.position)
            self.start_frame=self.slices.frame(start)
            self._start_stream(start,0,self.slices.samples,1)
        else:
            self._start_stream(sample_at(self.start_frame,fps),sample_at(a,fps),sample_at(b,fps),1)

    def _start_stream(self,start,a,b,first_pass):
        self.first_pass=first_pass
        self.stream_speed=self.speed
        self.device=PCMDevice(self.slices or self.pcm,start,a,b,self.passes,
                              speed=self.speed,first_pass=first_pass)
        fmt=QAudioFormat(); fmt.setSampleRate(RATE); fmt.setChannelCount(2); fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        output=QMediaDevices.defaultAudioOutput()
        self.has_audio_device=not output.isNull() and output.isFormatSupported(fmt)
        if self.has_audio_device:
            self.sink=QAudioSink(output,fmt,self.parent)
            self.sink.setBufferSize(19200); self.sink.setVolume(self.volume); self.sink.start(self.device)
            self.has_audio_device=self.sink.error().value==0
            if not self.has_audio_device: self.sink.reset(); self.sink.deleteLater(); self.sink=None
        self.started=time.perf_counter()
        self.last_elapsed=0.
        if self.sink:
            self.audio_buffer=(self.sink.bufferSize() or 19200)/(RATE*SAMPLE_BYTES)
        trace('Stream start sample=%d bounds=%d..%d speed=%s pass=%d audio=%s buffer_ms=%.1f',
              start,a,b,self.speed,first_pass,self.has_audio_device,self.audio_buffer*1000 if self.sink else 0.)
        self.running=True
        self.suspended=False

    def elapsed(self):
        now=time.perf_counter()
        elapsed=now-self.started
        if self.sink:
            state=self.sink.state().name
            if state=='StoppedState':
                trace('Audio sink stopped unexpectedly, continuing with video clock after %.3fs',elapsed)
                self.sink.deleteLater(); self.sink=None; self.has_audio_device=False
            elif state!='IdleState' or not self.device.finished:
                # The device reports completed audio blocks. Between reports the
                # video clock runs continuously within one audio buffer of them.
                audio=self.sink.processedUSecs()/1e6
                bounded=max(self.last_elapsed,audio-self.audio_buffer,min(elapsed,audio+self.audio_buffer))
                self.started+=elapsed-bounded
                elapsed=bounded
        self.last_elapsed=elapsed
        return elapsed

    def _cursor(self,elapsed):
        consumed=int(elapsed*RATE*self.stream_speed)
        first=self.device.b-self.device.start
        full=self.device.b-self.device.a
        total=first+(self.passes-self.first_pass)*full if self.passes else None
        if total is not None and consumed>=total:
            return self.device.b,self.passes,total
        if consumed<first:
            return self.device.start+consumed,self.first_pass,None
        loops,offset=divmod(consumed-first,full)
        return self.device.a+offset,self.first_pass+1+loops,None

    def clock(self):
        if not self.running: return self.start_frame,1,True
        sample,pass_number,ended_at=self._cursor(self.elapsed())
        if ended_at is not None:
            done=True
            if self.sink:
                drained=self.device.finished and self.sink.state().name=='IdleState'
                done=drained or self.sink.processedUSecs()*RATE*self.stream_speed>=ended_at*1_000_000
            self.next_tick_ms=10
            return self.b-1,pass_number,done
        if self.slices:
            frame,remaining=self.slices.frame_timing(sample)
        else:
            frame,remaining=frame_timing(sample_at(self.a,self.fps)+sample-self.device.a,self.fps)
        self.next_tick_ms=max(1,math.ceil(min(remaining,self.device.b-sample)*1000/(RATE*self.stream_speed)))
        return min(self.b-1,frame),pass_number,False

    def set_speed(self,speed):
        if speed not in PLAYBACK_SPEEDS: raise ValueError(f'Unsupported playback speed: {speed}')
        self.speed=float(speed)
        if self.running and self.speed!=self.stream_speed:
            self._change_stream_speed(self.elapsed())

    def _change_stream_speed(self,elapsed):
        sample,pass_number,ended_at=self._cursor(elapsed)
        if ended_at is not None: return False
        a,b=self.device.a,self.device.b
        # The sink has read ahead. Discard its buffer and resume from the
        # presentation clock, including the offset within the current frame.
        self._close_stream()
        self._start_stream(sample,a,b,pass_number)
        return True

    def set_loop(self,enabled):
        if not (self.running or self.suspended): return
        current=self._cursor(self.last_elapsed if self.suspended else self.elapsed())[1]
        self.passes=0 if enabled else current
        if self.device:
            self.device.passes=self.passes
            if enabled and self.device.finished:
                self.device.finished=False
                self.device.readyRead.emit()
    def hold(self):
        self.elapsed()
        if self.sink: self.sink.suspend()
        self.running=False; self.suspended=True
    def resume(self):
        if self.speed!=self.stream_speed and self._change_stream_speed(self.last_elapsed): return
        self.started=time.perf_counter()-self.last_elapsed
        if self.sink: self.sink.resume()
        self.running=True; self.suspended=False
    def _close_stream(self):
        if self.device and hasattr(self,'last_elapsed'):
            trace('Stream stop elapsed=%.3fs audio=%s',self.last_elapsed,self.sink is not None)
        if self.sink: self.sink.reset(); self.sink.deleteLater(); self.sink=None
        if self.device: self.device.close(); self.device=None
    def stop(self):
        self.running=False; self.suspended=False
        self._close_stream()
        if self.pcm: self.pcm.close(); self.pcm=None
    def set_volume(self,value):
        self.volume=value
        if self.sink: self.sink.setVolume(value)
