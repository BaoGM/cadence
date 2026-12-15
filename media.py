# SPDX-License-Identifier: GPL-3.0-only
from __future__ import annotations
import hashlib, json, os, subprocess, tempfile, threading, uuid, time, logging
from cache_ram import FrameCache
from media_inputs import local_input_args, open_local_media
from project_io import read_object
from collections import OrderedDict
from progress_values import FFmpegProgress
from fractions import Fraction
from pathlib import Path
import numpy as np
from model import RATE, sample_at, TimelinePCM

class Cancelled(Exception): pass

PREVIEW_SIZES={'480p':(854,480),'720p':(1280,720),'1080p':(1920,1080),'4k':(3840,2160)}

def ffmpeg(): return str(Path(__file__).parent/'vendor'/'ffmpeg.exe')

def cache_root(create=True):
    root = Path(os.environ.get('CADENCE_CACHE',Path(os.environ.get('LOCALAPPDATA',tempfile.gettempdir()))/'CadenceStudio-2'/'cache'))
    if create: root.mkdir(parents=True,exist_ok=True)
    return root

def run_ffmpeg(args, progress=None, cancel=None, duration=0):
    progress = progress or (lambda value,message:None)
    with tempfile.TemporaryFile(mode='w+b') as err:
        proc = subprocess.Popen([ffmpeg(),'-hide_banner','-loglevel','error','-nostdin','-y',*local_input_args(args),'-progress','pipe:1'],stdout=subprocess.PIPE,stderr=err,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        stopped = threading.Event()
        def watch():
            while not stopped.wait(.1):
                if cancel and cancel.is_set():
                    try: proc.kill()
                    except OSError: pass
                    return
        watcher = threading.Thread(target=watch,daemon=True)
        watcher.start()
        last_progress=0.0; progress_values=FFmpegProgress(duration)
        try:
            for raw in proc.stdout:
                line = raw.decode('utf-8',errors='replace').strip()
                if line.startswith('out_time_us='):
                    now=time.monotonic()
                    if now-last_progress>=.1:
                        last_progress=now
                        progress(progress_values.update(line.split('=',1)[1]),'Traitement des médias')
            code = proc.wait()
            if cancel and cancel.is_set(): raise Cancelled()
            if code:
                err.seek(max(0, err.seek(0,os.SEEK_END)-16000))
                raise RuntimeError(err.read().decode('utf-8',errors='replace')[-3500:] or f'FFmpeg : erreur {code}')
            progress(1.,'Traitement des médias')
        finally:
            stopped.set()
            if proc.poll() is None: proc.kill(); proc.wait()
            proc.stdout.close()


def probe(path):
    with open_local_media(str(path)) as container:
        # Album art has a nominal video rate (often 90,000 fps), not a timeline.
        covers_only=all(v.disposition & type(v.disposition).attached_pic for v in container.streams.video)
        if covers_only or (Path(path).suffix.lower() in ('.wav','.mp3','.flac','.aac','.m4a') and container.streams.audio):
            if not container.streams.audio: raise ValueError('Ce média ne contient aucune piste audio ou vidéo.')
            a=container.streams.audio[0]
            span=Fraction(a.time_base)*a.duration if a.duration and a.time_base else None
            duration=float(span) if span else float(container.duration or 0)/1e6
            return dict(fps='24',width=1280,height=720,duration=duration,audio_span=span,video_start=0,has_audio=True,has_video=False,hdr=False,frames=0,codec=a.codec_context.name,container=container.format.name)
        v = container.streams.video[0]
        fps = Fraction(v.average_rate or v.guessed_rate or 24).limit_denominator(1001000)
        if not 1 <= fps <= 240 and v.codec_context.name=='gif':
            # GIF can merge static frames into long holds. Normalize the preview
            # rate, while FFmpeg retains their timestamps and full duration.
            guessed=Fraction(v.guessed_rate or 24)
            fps=guessed if 1<=guessed<=240 else Fraction(24)
        if not 1 <= fps <= 240: raise ValueError('Cadence non prise en charge (1 à 240 images/s).')
        duration = float(v.duration*v.time_base) if v.duration else float(container.duration or 0)/1e6
        start = float((v.start_time or 0)*v.time_base)
        hdr = str(v.codec_context.color_trc) in ('16','18')
        fmt=v.codec_context.format
        alpha=bool(fmt and (fmt.name=='pal8' or any(c.is_alpha for c in fmt.components))) or v.metadata.get('alpha_mode')=='1'
        return {'fps':str(fps),'width':v.codec_context.width,'height':v.codec_context.height,'duration':duration,'video_start':start,'has_audio':bool(container.streams.audio),'hdr':hdr,'frames':v.frames,'codec':v.codec_context.name,'container':container.format.name,'has_alpha':alpha}


def waveform_peaks(path,points=6000,cancel=None):
    """Read bounded blocks, preserving the original stereo peak bins."""
    size=Path(path).stat().st_size
    if not size: return np.zeros(1,np.float32)
    if size%2: raise ValueError('Durée audio décodée incorrecte.')
    length=size//2
    step=max(1,(length+points-1)//points)
    peaks=np.zeros((length+step-1)//step,np.float32)
    # A bin can itself exceed a block on a very long track.
    block=524288
    with open(path,'rb') as stream:
        for start in range(0,length,block):
            if cancel and cancel.is_set(): raise Cancelled()
            count=min(block,length-start)
            raw=stream.read(count*2)
            if len(raw)!=count*2: raise OSError('Durée audio décodée incorrecte.')
            values=np.frombuffer(raw,dtype='<i2').astype(np.int32)
            np.abs(values,out=values)
            first=start//step
            offsets=np.arange(first*step-start,count,step,dtype=np.intp)
            offsets[0]=0
            maxima=np.maximum.reduceat(values,offsets)
            target=peaks[first:first+len(maxima)]
            np.maximum(target,maxima,out=target)
    peaks/=32768
    return peaks


def audio_frames(source,info,fps,cancel):
    """Only trust sample counts, never the bit rate estimate of raw ADTS."""
    import math
    span=info.get('audio_span')
    if info['container']=='aac' or (not span and info['container']=='flac'):
        with open_local_media(str(source)) as container:
            stream=container.streams.audio[0]
            ticks=0
            for packet in container.demux(stream):
                if cancel and cancel.is_set(): raise Cancelled()
                if not packet.size: continue
                if not packet.duration or packet.duration<0: return 0
                ticks+=packet.duration
            span=Fraction(stream.time_base)*ticks
    if not span or span<=0: return 0
    frames=math.ceil(math.ceil(span*RATE)*fps/RATE)
    if frames>2147483647: raise ValueError('Durée audio décodée incorrecte.')
    return frames

def ensure_waveform(data,cancel=None):
    path=Path(data['audio']).with_name('waveform-v1.npy')
    valid=False
    if path.exists():
        try:
            if path.stat().st_size<=65536:
                values=np.load(path,allow_pickle=False,mmap_mode='r')
                valid=values.ndim==1 and values.dtype==np.float32 and 0<len(values)<=6000 and np.isfinite(values).all()
                del values
        except (OSError,ValueError,TypeError,EOFError,OverflowError,AttributeError): pass
    if not valid:
        values=waveform_peaks(data['audio'],cancel=cancel) if data.get('has_audio',True) else np.zeros(1,np.float32)
        tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
        with tmp.open('wb') as f: np.save(f,values,allow_pickle=False)
        tmp.replace(path)
    data['waveform']=str(path)
    return data

def display_waveform(values):
    values=np.maximum(np.asarray(values,dtype=np.float32),0)
    audible=values[values>0]
    if not len(audible): return values
    # Robust visual gain avoids a single transient flattening the rest of the clip.
    scale=max(float(np.percentile(audible,95)),1/32768)
    return np.clip(values/scale,0,1)


def direct_preview(source,info,fps,quality,cancel=None):
    source_fps=Fraction(info['fps'])
    def reject(reason):
        logging.info('Direct preview rejected: %s; source=%s',reason,source)
        return None
    if info['codec']=='gif': return reject('animated GIF requires normalization')
    if not any(name in info['container'].split(',') for name in ('mov','mp4','avi')): return reject('container requires normalization')
    if not np.isfinite(info['duration']) or info['duration']<=0: return reject('video duration unavailable')
    regular=bool(info['frames']) and abs(info['duration']*float(source_fps)-info['frames'])<=.1
    reason='regular timestamps' if regular else 'frame count/duration mismatch or missing frame count'
    started=time.perf_counter()
    with open_local_media(str(source)) as container:
        stream=container.streams.video[0]
        sar=stream.sample_aspect_ratio
        first=None; previous=None; rotation=0
        for index,frame in enumerate(container.decode(video=0)):
            if cancel and cancel.is_set(): raise Cancelled()
            if frame.pts is None: return reject('missing frame timestamp')
            angle=getattr(frame,'rotation',0)
            if angle%90: return reject(f'unsupported rotation {angle}')
            rotation=int(angle)%360
            stamp=Fraction(frame.pts)*frame.time_base
            if first is None: first=stamp
            if previous is not None and stamp<previous: return reject('non-monotonic timestamps')
            previous=stamp
            if abs((stamp-first)*source_fps-index)>Fraction(1,100):
                regular=False; reason='variable or rounded frame timestamps'
            if index>=15: break
        if first is None: raise ValueError('Aucune image décodable dans ce fichier.')
    width,height=info['width'],info['height']
    if rotation in (90,270): width,height=height,width
    if quality!='native':
        mw,mh=PREVIEW_SIZES[quality]; ratio=min(1,mw/width,mh/height)
        width=max(2,int(width*ratio)//2*2); height=max(2,int(height*ratio)//2*2)
    logging.info('Direct preview validation %.3fs: mode=%s reason=%s sar=%s rotation=%s source=%s',time.perf_counter()-started,'frames' if regular else 'timestamps',reason,sar,rotation,source)
    return {'start':str(first),'size':(width,height),'timestamps':not regular,'rotation':rotation}


def prepare_media(path, fps=None, progress=None, cancel=None, quality='native',cadence=None,defer_audio=False):
    from cadence_change import settings,video_filter,audio_filter
    cadence=settings(cadence)
    import av
    progress = progress or (lambda value,message:None)
    started=time.perf_counter()
    source = Path(path).resolve()
    stat = source.stat()
    info = probe(source)
    logging.info('Media metadata %.3fs: codec=%s container=%s fps=%s frames=%s duration=%.6fs size=%sx%s source=%s',time.perf_counter()-started,info['codec'],info['container'],info['fps'],info['frames'],info['duration'],info['width'],info['height'],source)
    if info['hdr']: raise ValueError('Cadence accepte les médias SDR. Convertissez ce média HDR en SDR avant import.')
    fps = Fraction(fps or info['fps'])
    duration=info['duration']/float(Fraction(cadence['speed'])) if cadence else info['duration']
    if quality not in ('native',*PREVIEW_SIZES): raise ValueError('Qualité d’aperçu inconnue.')
    variant='|cadence-v1-'+json.dumps(cadence,sort_keys=True) if cadence else ''
    key = hashlib.sha256(f'{source}|{stat.st_size}|{stat.st_mtime_ns}|{fps}|proxy-v7-{quality}{variant}'.encode()).hexdigest()[:24]
    root = cache_root()/key
    root.mkdir(parents=True,exist_ok=True)
    manifest = root/'media.json'
    from audio_prepare import MANIFEST_BYTES, write_manifest
    cached=None
    if manifest.exists():
        try:
            data = read_object(manifest,MANIFEST_BYTES)
            audio=root/'audio.s16'
            if (data.get('id')==key and data.get('path')==str(source) and data.get('fps')==str(fps)
                    and data.get('audio')==str(audio) and type(data.get('frames')) is int and data['frames']>0
                    and data.get('proxy') in (str(source),str(root/'preview.avi'))
                    and Path(data['proxy']).is_file() and audio.stat().st_size==sample_at(data['frames'],fps)*4):
                cached=data
        except (ValueError,KeyError,TypeError,OSError): pass
    if cached is not None:
        cached['has_alpha']=info.get('has_alpha',False)
        if cached.get('audio_pending'):
            if not defer_audio:
                from audio_prepare import prepare_audio
                cached=prepare_audio(cached,progress,cancel)
        else: ensure_waveform(cached,cancel)
        progress(1,'Aperçu retrouvé dans le cache')
        return cached
    proxy = root/'preview.avi'
    audio = root/'audio.s16'
    if info.get('has_video') is False:
        if defer_audio and not cadence and source.suffix.lower() in ('.flac','.aac','.m4a','.wav','.mp3'):
            frames=audio_frames(source,info,fps,cancel)
            if frames:
                from audio_prepare import create_audio_file
                create_audio_file(audio,sample_at(frames,fps)*4)
                data=dict(id=key,path=str(source),name=source.name,size=stat.st_size,mtime_ns=stat.st_mtime_ns,
                          fps=str(fps),original_fps=str(fps),frames=frames,width=1280,height=720,
                          proxy_width=1280,proxy_height=720,proxy=str(source),audio=str(audio),
                          has_audio=True,has_video=False,preview_quality=quality,audio_pending=True)
                write_manifest(data)
                progress(1,'Média prêt')
                return data
        effect=audio_filter(cadence)
        run_ffmpeg(['-i',str(source),'-map','0:a:0','-vn',*(['-af','aresample=48000'+effect] if effect else []),'-ar',str(RATE),'-ac','2','-c:a','pcm_s16le','-f','s16le',str(audio)],lambda p,m:progress(p*.95,'Préparation de l’audio'),cancel,duration)
        import math
        frames=math.ceil(Fraction(audio.stat().st_size//4,RATE)*fps)
        if not frames: raise ValueError('Aucun échantillon audio décodable dans ce fichier.')
        with audio.open('r+b') as out: out.truncate(sample_at(frames,fps)*4)
        data=dict(id=key,path=str(source),name=source.name,size=stat.st_size,mtime_ns=stat.st_mtime_ns,fps=str(fps),original_fps=str(fps),frames=frames,width=1280,height=720,proxy_width=1280,proxy_height=720,proxy=str(source),audio=str(audio),has_audio=True,has_video=False,preview_quality=quality)
        if cadence: data['cadence']=cadence
        ensure_waveform(data,cancel); write_manifest(data)
        progress(1,'Média prêt'); logging.info('Audio preparation %.3fs: %s',time.perf_counter()-started,source)
        return data
    try: direct=None if cadence else direct_preview(source,info,fps,quality,cancel)
    except av.error.FFmpegError:
        logging.exception('Direct decoder unavailable; preparing FFmpeg preview: %s',source)
        direct=None
    progress(0,'Préparation de la vidéo image par image')
    if direct:
        from cadence_change import rounded
        count=Fraction(str(info['duration']))*fps if direct['timestamps'] else Fraction(info['frames'])*fps/Fraction(info['fps'])
        proxy=source; frames=max(1,rounded(count)); pw,ph=direct['size']
    else:
        logging.info('Full preview conversion: reason=%s duration=%.3fs quality=%s source=%s','cadence change' if cadence else 'direct preview unavailable',duration,quality,source)
        if quality=='native': scale='scale=iw:ih'
        else:
            width,height=PREVIEW_SIZES[quality]
            scale=f'scale=w=min({width}\\,iw):h=min({height}\\,ih):force_original_aspect_ratio=decrease:force_divisible_by=2'
        vf = video_filter(fps,cadence)+f',{scale},setsar=1'
        run_ffmpeg(['-i',str(source),'-map','0:v:0','-vf',vf,'-an','-c:v','mjpeg','-q:v','3','-threads',str(min(4,os.cpu_count() or 2)),'-pix_fmt','yuvj420p',str(proxy)],lambda p,m:progress(p*.8,'Préparation de l’aperçu'),cancel,duration)
        with open_local_media(str(proxy)) as c:
            v = c.streams.video[0]
            frames = v.frames
            pw,ph = v.codec_context.width,v.codec_context.height
            if not frames: frames = sum(1 for _ in c.decode(video=0))
    if not frames: raise ValueError('Aucune image décodable dans ce fichier.')
    samples = sample_at(frames,fps)
    from audio_prepare import create_audio_file,prepare_audio
    create_audio_file(audio,samples*4)
    data = {'id':key,'path':str(source),'name':source.name,'size':stat.st_size,'mtime_ns':stat.st_mtime_ns,'fps':str(fps),'original_fps':info['fps'],'frames':frames,'width':info['width'],'height':info['height'],'proxy_width':pw,'proxy_height':ph,'proxy':str(proxy),'audio':str(audio),'has_audio':info['has_audio']}
    data['preview_quality']=quality
    data['has_alpha']=info.get('has_alpha',False)
    data['video_start']=info['video_start']
    data['audio_pending']=bool(info['has_audio'])
    if cadence: data['cadence']=cadence
    if direct:
        data.update(direct_start=direct['start'],direct_fps=info['fps'],direct_frames=info['frames'],direct_timestamps=direct['timestamps'],preview_rotation=direct['rotation'])
        if direct['rotation'] in (90,270): data['width'],data['height']=info['height'],info['width']
    write_manifest(data)
    if info['has_audio']:
        if not defer_audio: data=prepare_audio(data,lambda p,m:progress(.8+p*.19,m),cancel)
    else:
        ensure_waveform(data,cancel); write_manifest(data)
    progress(1,'Média prêt')
    logging.info('Media preparation %.3fs, direct=%s, duration=%.3fs, source=%s',time.perf_counter()-started,bool(direct),info['duration'],source)
    return data


def validate_media(info):
    path = Path(info['path'])
    if not path.is_file(): raise FileNotFoundError(f'Média source introuvable : {path}')
    st = path.stat()
    if st.st_size != info['size'] or st.st_mtime_ns != info['mtime_ns']:
        raise ValueError(f'Le média source a changé depuis l’import : {path.name}. Réimportez-le dans un nouveau projet.')


def exposure_lut(ev):
    values = np.arange(256,dtype=np.float64)/255
    linear = np.where(values <= .04045,values/12.92,((values+.055)/1.055)**2.4)
    linear = np.clip(linear * (2**float(ev)),0,1)
    encoded = np.where(linear <= .0031308,linear*12.92,1.055*linear**(1/2.4)-.055)
    return np.clip(np.floor(encoded*255+.5),0,255).astype(np.uint8)


def exposure_filter(ev):
    gain = 2**float(ev)
    linear = 'if(lte(val/255,0.04045),val/255/12.92,pow((val/255+0.055)/1.055,2.4))'
    exposed = f'clip(({linear})*{gain:.12f},0,1)'
    result = f'floor(255*if(lte({exposed},0.0031308),12.92*{exposed},1.055*pow({exposed},1/2.4)-0.055)+0.5)'
    return "lutrgb=r='"+result+"':g='"+result+"':b='"+result+"'"

class DecodeSuperseded(Exception):
    pass


def prefetch_frames(media,index,start,end,budget,backward=True,reverse=False):
    size=max(1,media.get('proxy_width',media.get('width',1280))*media.get('proxy_height',media.get('height',720))*3)
    radius=max(1,min(48,int(budget)//size//4))
    higher=range(index+1,min(end,index+radius+1))
    lower=range(index-1,max(start,index-radius)-1,-1)
    ahead=[(media,i) for i in (lower if reverse else higher)]
    if not backward: return ahead
    behind=[(media,i) for i in (higher if reverse else lower)]
    return ahead[:2]+behind+ahead[2:]


def preview_frame_index(media,index):
    if media.get('direct_timestamps'): return index
    if 'direct_fps' not in media: return index
    value=Fraction(2*index+1,2)*Fraction(media['direct_fps'])/Fraction(media['fps'])
    return max(0,min(media['direct_frames']-1,-(-value.numerator//value.denominator)-1))


def frame_cache_key(media,index):
    timing=(media['fps'],media['direct_start']) if media.get('direct_timestamps') else None
    key=(media['proxy'],media.get('size'),media.get('mtime_ns'),media.get('preview_quality','native'),preview_frame_index(media,index),timing)
    return (*key,'rgba') if media.get('read_alpha') else key


class PreviewReader:
    def __init__(self, budget=None, cache=None, max_containers=8, retain_decoded=False):
        self.containers = OrderedDict(); self.decoders={}; self.positions={}; self.pending={}; self.targets={}
        self.max_containers=max(1,int(max_containers))
        self.cache = cache if cache is not None else FrameCache(budget)
        self.owns_cache = cache is None
        self.retain_decoded=retain_decoded
        self.hardware=set(); self.hardware_failed=set(); self.hardware_reformatters={}
        self.timestamp_readers={}
    def pixels(self,frame,media):
        width,height=media.get('proxy_width',frame.width),media.get('proxy_height',frame.height)
        rotation=media.get('preview_rotation',0)
        if rotation in (90,270): width,height=height,width
        alpha=media.get('has_alpha') or media.get('read_alpha')
        pixels=frame.to_ndarray(format='rgba' if alpha else 'rgb24',width=width,height=height)
        if alpha and not media.get('read_alpha'):
            pixels=((pixels[:,:,:3].astype(np.uint16)*pixels[:,:,3:4]+127)//255).astype(np.uint8)
        return np.ascontiguousarray(np.rot90(pixels,rotation//90)) if rotation else pixels
    def read(self, media, index, superseded=None):
        if media.get('has_video') is False: return np.zeros((media['proxy_height'],media['proxy_width'],3),np.uint8)
        identity=(media['proxy'],media.get('size'),media.get('mtime_ns'))
        try: return self._read(media,index,superseded)
        except DecodeSuperseded: raise
        except Exception:
            if identity not in self.hardware: raise
            logging.warning('Hardware preview failed at frame %s; retrying software: %s',index,media['proxy'],exc_info=True)
            self.hardware.discard(identity); self.hardware_failed.add(identity)
            self.hardware_reformatters.pop(identity,None)
            self.timestamp_readers.pop(identity,None)
            self.cache.discard_decoded_source(identity)
            container=self.containers.pop(identity,None)
            if container is not None: container.close()
            self.decoders.pop(identity,None); self.positions.pop(identity,None); self.pending.pop(identity,None); self.targets.pop(identity,None)
            return self._read(media,index,superseded)
    def _read(self, media, index, superseded=None):
        if media.get('has_video') is False: return np.zeros((media['proxy_height'],media['proxy_width'],3),np.uint8)
        import av
        identity=(media['proxy'],media.get('size'),media.get('mtime_ns'))
        key = frame_cache_key(media,index)
        index=preview_frame_index(media,index)
        cached = self.cache.get(key)
        if cached is not None: return cached
        if self.retain_decoded and not media.get('direct_timestamps'):
            decoded=self.cache.get_decoded((identity,index))
            if decoded is not None:
                if superseded is not None and superseded(): raise DecodeSuperseded()
                arr=self.pixels(decoded,media); self.cache.put(key,arr); return arr
        path = media['proxy']
        if identity not in self.containers:
            while len(self.containers)>=self.max_containers:
                old,container=self.containers.popitem(last=False)
                self.decoders.pop(old,None); self.positions.pop(old,None); self.pending.pop(old,None); self.targets.pop(old,None); container.close()
                self.hardware.discard(old)
                self.hardware_reformatters.pop(old,None)
                self.timestamp_readers.pop(old,None)
            from hardware_decode import open_preview
            container,hardware=open_preview(path,identity in self.hardware_failed,share_delete='direct_fps' in media)
            self.containers[identity]=container
            if hardware: self.hardware.add(identity)
        self.containers.move_to_end(identity)
        c = self.containers[identity]
        v = c.streams.video[0]
        if media.get('direct_timestamps'):
            from timestamp_preview import TimestampPreview
            timing=(str(media['direct_start']),str(media['fps']))
            saved=self.timestamp_readers.get(identity)
            if saved is None or saved[:2]!=timing:
                saved=(*timing,TimestampPreview(c,*timing))
                self.timestamp_readers[identity]=saved
                self.decoders.pop(identity,None)
            frame=saved[2].read(index,superseded)
            arr=self.pixels(frame,media); self.cache.put(key,arr)
            return arr
        if self.timestamp_readers.pop(identity,None) is not None:
            self.decoders.pop(identity,None)
        fps = Fraction(media.get('direct_fps',media['fps']))
        origin=Fraction(media.get('direct_start','0'))
        previous=self.positions.get(identity,-1000)
        resume=identity in self.pending and previous<=index<=max(previous,self.targets.get(identity,previous))+32
        if identity not in self.decoders or not (resume or previous<index<=previous+32):
            ts = int((Fraction(index,1)/fps+origin)/v.time_base)
            c.seek(ts,stream=v,backward=True)
            self.decoders[identity]=c.decode(video=0)
            self.pending.pop(identity,None); self.positions.pop(identity,None); self.targets[identity]=index
        arr = None
        retained=min(48,self.cache.budget//4//max(1,media.get('width',3840)*media.get('height',2160)*3)) if self.retain_decoded else 0
        while True:
            frame=self.pending.pop(identity,None)
            if frame is None:
                try: frame=next(self.decoders[identity])
                except StopIteration: break
            if frame.pts is None: continue
            if identity in self.hardware:
                planar={'nv12':'yuv420p','p010le':'yuv420p10le'}.get(frame.format.name)
                if planar:
                    if identity not in self.hardware_reformatters: self.hardware_reformatters[identity]=av.video.reformatter.VideoReformatter()
                    frame=self.hardware_reformatters[identity].reformat(frame,format=planar)
            current = round((Fraction(frame.pts)*frame.time_base-origin)*fps)
            self.positions[identity]=current
            if superseded is not None and superseded():
                self.pending[identity]=frame
                raise DecodeSuperseded()
            if self.retain_decoded and index-retained<=current<=index:
                self.cache.put_decoded((identity,current),frame)
            if current >= index:
                if current != index: raise RuntimeError(f'Image {index} non trouvée dans l’aperçu ({current}).')
                arr = self.pixels(frame,media)
                break
        if arr is None: raise RuntimeError(f'Image {index} indisponible.')
        self.cache.put(key,arr)
        return arr
    def close(self):
        for c in self.containers.values(): c.close()
        self.containers.clear(); self.decoders.clear(); self.positions.clear(); self.pending.clear(); self.targets.clear()
        self.hardware.clear(); self.hardware_failed.clear(); self.hardware_reformatters.clear()
        self.timestamp_readers.clear()
        if self.owns_cache: self.cache.clear()


def gif_media_inputs(media, sources, retained, directory, cancel):
    inputs = dict(media)
    for key in sources:
        info = media[key]
        try:
            validate_media(info)
        except FileNotFoundError:
            recovered = retained.copy_missing(info, directory, cancel) if retained is not None else None
            if recovered:
                inputs[key] = dict(info, path=recovered)
                logging.info('GIF source recovered from retained media')
                continue
            proxy = Path(info.get('proxy', ''))
            if proxy.name != 'preview.avi' or proxy == Path(info['path']) or not proxy.is_file():
                raise
            # A generated preview already includes the media's rate and speed conversion.
            inputs[key] = dict(info, path=str(proxy), cadence=None)
            logging.info('GIF source recovered from the generated preview')
    return inputs


def encode_gif(inputs, filters, source_label, output, progress=None, cancel=None, duration=0):
    # Two passes keep one palette for the clip without buffering all decoded frames in a split.
    with tempfile.TemporaryDirectory(prefix='cadence-palette-') as tmp:
        palette = Path(tmp)/'palette.png'
        script = Path(tmp)/'filters.txt'
        palette_index = inputs.count('-i')
        stages = (
            (f'[{source_label}]palettegen[gifout]', [], ['-frames:v','1','-update','1',str(palette)],
             0.,.40,'Préparation de la palette GIF'),
            (f'[{source_label}][{palette_index}:v:0]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle[gifout]',
             ['-i',str(palette)], ['-loop','0',str(output)],.40,.60,'Encodage GIF'),
        )
        for graph, extra_inputs, output_options, base, weight, phase in stages:
            if cancel and cancel.is_set(): raise Cancelled()
            script.write_text(';\n'.join([*filters,graph]),encoding='utf-8')
            def report(value, message):
                if progress: progress(base + weight*value, phase)
            report(0.,phase)
            run_ffmpeg([*inputs,*extra_inputs,'-/filter_complex',str(script),'-map','[gifout]',
                        '-an',*output_options],report,cancel,duration)


def export_video(state, media, fps, output, apply_exposure=True, progress=None, cancel=None, onion=None, retained=None,
                 *, profile=None, first_frame=1001, drawings_only=False, selection_only=False):
    from studio_export import selected_profile, output_filter, write_sequence
    from export_selection import audio_blocks, selected_export_ranges, selected_render_state
    progress = progress or (lambda p,m:None)
    if not state.length: raise ValueError('La timeline est vide.')
    original = state
    ranges = ((0, state.length),)
    if selection_only:
        ranges = selected_export_ranges(state)
        if not ranges:
            raise ValueError('Sélectionnez une plage à exporter.')
        state = selected_render_state(state, ranges)
        media = dict(media)
    output = Path(output).resolve()
    extension = output.suffix.lower()
    studio = selected_profile(profile, extension)
    sequence = bool(studio and studio.sequence)
    transparent = bool(studio and studio.alpha)
    if drawings_only and not transparent:
        raise ValueError('Choisissez un format avec canal alpha pour les dessins seuls.')
    if not studio and extension not in ('.mp4','.mov','.gif','.wav','.mp3'):
        raise ValueError('Format d’export inconnu.')
    try:
        with tempfile.TemporaryFile(dir=output.parent,prefix='.cadence-write-'): pass
    except PermissionError as error:
        raise ValueError('Ce dossier est protégé. Choisissez un autre dossier pour l’export.\n'+str(output.parent)) from error
    audio_only = extension in ('.wav','.mp3')
    gif = extension == '.gif'
    include_audio = not (gif or sequence or drawings_only)
    logging.info('Timeline export: format=%s fps=%s frames=%d tracks=%d media=%d drawings=%d',
                 extension,fps,state.length,len(state.tracks),len(media),len(state.drawings))
    video_segments=tuple(s for track in state.tracks for s in track.segments)
    audio_segments=tuple(s for track in state.tracks for s in track.audible)
    sources = [] if drawings_only else list(dict.fromkeys(s.media for s in video_segments if s.media is not None and not s.muted and media[s.media].get('has_video',True)))
    for key in dict.fromkeys(s.media for s in original.all_segments if s.media is not None):
        source = Path(media[key]['path']).resolve()
        if source == output or (output.exists() and source.exists() and source.samefile(output)):
            raise ValueError('Choisissez un fichier différent du média source.')
    partial = output.with_name(output.stem+'.'+uuid.uuid4().hex[:8]+'.partial'+output.suffix)
    with tempfile.TemporaryDirectory(prefix='cadence-export-') as tmp:
        pcm_path = Path(tmp)/'timeline.s16'
        if gif:
            media = gif_media_inputs(media, sources, retained, tmp, cancel)
        else:
            required = [] if audio_only else list(sources)
            if include_audio:
                required.extend(s.media for s in audio_segments if s.media is not None and not s.muted)
            for key in dict.fromkeys(required):
                validate_media(media[key])
        if include_audio:
            audio_keys = dict.fromkeys(s.media for s in audio_segments if s.media is not None and not s.muted)
            for key in audio_keys:
                if media[key].get('audio_pending'):
                    from audio_prepare import prepare_audio
                    media[key]=prepare_audio(media[key],lambda p,m:progress(0,m),cancel)
            from composite_media import MixedPCM
            pcm = MixedPCM(original,media,fps,source_keys=audio_keys if selection_only else None)
            try:
                total_samples = sample_at(state.length, fps)
                with pcm_path.open('wb') as out:
                    for start, chunk in audio_blocks(pcm, ranges, fps):
                        if cancel and cancel.is_set(): raise Cancelled()
                        out.write(chunk)
                        progress(.1*start/max(1,total_samples),'Assemblage de l’audio')
            finally: pcm.close()
        if audio_only:
            codec = ['-c:a','pcm_s16le','-rf64','auto'] if extension=='.wav' else ['-c:a','libmp3lame','-b:a','192k']
            args = ['-f','s16le','-ar',str(RATE),'-ac','2','-i',str(pcm_path),'-vn',*codec,str(partial)]
            try:
                run_ffmpeg(args,lambda p,m:progress(.1+.9*p,'Encodage audio'),cancel,float(state.length/fps))
                if cancel and cancel.is_set(): raise Cancelled()
                partial.replace(output)
            finally:
                if partial.exists(): partial.unlink()
            progress(1,'Export terminé')
            return str(output)
        if state.second_track is not None or drawings_only:
            from composite_media import canvas_size
            width,height=canvas_size(original,media)
        else:
            first = next((media[s.media] for s in original.segments if s.media is not None
                          and not s.muted and media[s.media].get('has_video',True)),
                         next(iter(media.values()), {'width':1280,'height':720}))
            width,height = first['width'],first['height']
        if studio and profile=='dnxhr' and (width<256 or height<120):
            raise ValueError('Le DNxHR nécessite une image d’au moins 256 × 120 pixels.')
        if not gif and not studio:
            width,height=width//2*2,height//2*2
        if sources and any(clip.warp and not clip.muted for clip in video_segments):
            from time_warp import export_tracks
            state,media,sources=export_tracks(state,media,sources,progress,cancel)
        if sources and any(clip.reversed and not clip.muted for clip in video_segments):
            from reverse_export import prepare_reversed_video
            state,media,sources=prepare_reversed_video(state,media,sources,fps,tmp,progress,cancel)
        args,filters = [],[]
        for key in sources: args += ['-i',media[key]['path']]
        if include_audio:
            args += ['-f','s16le','-ar',str(RATE),'-ac','2','-i',str(pcm_path)]
        single_track = state.second_track is None and not transparent and original.tracks[0].video_length == original.length
        for idx,key in enumerate(sources if single_track else []):
            occurrences = [j for j,s in enumerate(state.segments) if s.media == key and not s.muted]
            labels = ''.join(f'[src{j}]' for j in occurrences)
            from cadence_change import video_filter
            base = f'[{idx}:v:0]'+video_filter(fps,media[key].get('cadence'))+f',scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1'
            if len(occurrences)>1: base += f',split={len(occurrences)}'
            filters.append(base+labels)
        for i,seg in enumerate(state.segments if single_track else []):
            if seg.media not in sources or seg.muted:
                fmt=',format=rgba' if gif else ''
                filters.append(f'color=c=black:s={width}x{height}:r={fps}{fmt},trim=end_frame={seg.length},setpts=PTS-STARTPTS[v{i}]')
                continue
            from clip_geometry import geometry_filter,IDENTITY
            geometry=','+geometry_filter(seg,width,height) if seg.crop!=IDENTITY or seg.placement!=IDENTITY or seg.rotation else ''
            filters.append(f'[src{i}]trim=start_frame={seg.start}:end_frame={seg.end},setpts=PTS-STARTPTS'+geometry+f'[v{i}]')
        inputs = ''.join(f'[v{i}]' for i in range(len(state.segments)))
        if single_track:
            # A one-frame slice has no second timestamp for concat to infer its duration.
            clock = f',settb=expr=1/({fps}),setpts=N' if selection_only else ''
            filters.append(inputs+f'concat=n={len(state.segments)}:v=1:a=0{clock}[joined]')
        effect = exposure_filter(state.exposure)+',' if apply_exposure and state.exposure else ''
        if state.flip_h: effect+='hflip,'
        if state.flip_v: effect+='vflip,'
        if drawings_only:
            filters=[f'color=c=black@0:s={width}x{height}:r={fps},format=rgba,trim=end_frame={state.length}[drawbase]']
        elif single_track: filters.append('[joined]'+effect+'format=rgba[drawbase]')
        else:
            from track_export import video_graph
            filters=video_graph(state,media,sources,fps,width,height,apply_exposure,transparent)
        drawbase='drawbase'
        overlay_format=':format=auto' if gif or studio else ''
        if state.visible_gamma and not drawings_only:
            opacity = abs(state.visible_gamma) / 10.
            target = 255 if state.visible_gamma > 0 else 0
            channel = f'floor(val*(1-{opacity:.12g})+{target}*{opacity:.12g}+0.5)'
            mask_format='rgba' if transparent else 'rgb24'
            filters.append(f"[{drawbase}]format={mask_format},lutrgb=r='{channel}':g='{channel}':b='{channel}'[masked]")
            drawbase='masked'
        if original.drawings or state.drawings:
            from PySide6.QtCore import Qt
            flips=Qt.Orientation(0)
            if state.second_track is None and state.flip_h: flips|=Qt.Orientation.Horizontal
            if state.second_track is None and state.flip_v: flips|=Qt.Orientation.Vertical
        if original.drawings and onion and (onion[0] or onion[1]):
            from drawing import render_layer
            from drawing_cache import DrawingRasterCache
            drawing_cache=DrawingRasterCache()
            source_frames = (source for start, end in ranges for source in range(start, end))
            for frame, source_frame in enumerate(source_frames):
                if cancel and cancel.is_set(): raise Cancelled()
                image=render_layer(original.drawings,source_frame,width,height,*onion,cache=drawing_cache)
                if flips: image=image.flipped(flips)
                if not image.save(str(Path(tmp)/f'onion-{frame:08d}.png')): raise ValueError('Impossible de préparer les dessins.')
                progress(.1+.15*frame/state.length,'Préparation des pelures')
            index=sum(1 for arg in args if arg=='-i')
            args += ['-framerate',str(fps),'-i',str(Path(tmp)/'onion-%08d.png')]
            filters.append(f'[{drawbase}][{index}:v]overlay=shortest=1{overlay_format}[onionbase]')
            drawbase='onionbase'
        elif state.drawings:
            from drawing import render_marks
            for key in state.drawings:
                if not key.marks or key.start>=state.length: continue
                if cancel and cancel.is_set(): raise Cancelled()
                image=render_marks(key.marks,width,height)
                if flips: image=image.flipped(flips)
                image_path=Path(tmp)/f'drawing-{key.start}.png'
                if not image.save(str(image_path)): raise ValueError('Impossible de préparer les dessins.')
                input_index=sum(1 for arg in args if arg=='-i')
                args += ['-loop','1','-framerate',str(fps),'-i',str(image_path)]
                outlabel=f'draw{key.start}'
                filters.append(f"[{drawbase}][{input_index}:v]overlay=shortest=1{overlay_format}:enable='gte(n,{key.start})*lt(n,{key.end})'[{outlabel}]")
                drawbase=outlabel
        try:
            duration = float(Fraction(state.length,1)/fps)
            if gif:
                encode_gif(args,filters,drawbase,partial,lambda p,m:progress(.25+.75*p,m),cancel,duration)
            elif studio:
                filters.append(f'[{drawbase}]{output_filter(studio)}[out]')
                script = Path(tmp)/'filters.txt'
                script.write_text(';\n'.join(filters),encoding='utf-8')
                args += ['-/filter_complex',str(script),'-map','[out]',*studio.options,'-pix_fmt',studio.pixels,
                         '-r',str(fps),'-frames:v',str(state.length)]
                if not sequence:
                    args += ['-colorspace','bt709','-color_primaries','bt709','-color_trc','iec61966-2-1',
                             '-color_range','tv','-movflags','+faststart+write_colr']
                if include_audio: args += ['-map',f'{len(sources)}:a:0','-c:a','pcm_s16le']
                else: args += ['-an']
                def encode(target):
                    run_ffmpeg([*args,*target],lambda p,m:progress(.25+.75*p,'Encodage des images'),cancel,duration)
                if sequence:
                    first = write_sequence(studio,output,first_frame,state.length,encode,cancel)
                    progress(1,'Export terminé')
                    return str(first)
                encode([str(partial)])
            else:
                filters.append(f'[{drawbase}]format=yuv420p[out]')
                script = Path(tmp)/'filters.txt'
                script.write_text(';\n'.join(filters),encoding='utf-8')
                args += ['-/filter_complex',str(script),'-map','[out]','-map',f'{len(sources)}:a:0','-c:v','libx264','-preset','fast','-crf','18','-r',str(fps),'-c:a','aac','-b:a','192k','-movflags','+faststart']
                run_ffmpeg([*args,str(partial)],lambda p,m:progress(.1+.9*p,'Encodage vidéo et audio'),cancel,duration)
            if cancel and cancel.is_set(): raise Cancelled()
            partial.replace(output)
        finally:
            if partial.exists(): partial.unlink()
    progress(1,'Export terminé')
    return str(output)


def prepare_batch(paths,fps=None,progress=None,cancel=None,quality='native',defer_audio=False):
    """Bounded parallel import, ordered results and monotone progress."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    cancel=cancel or threading.Event(); progress=progress or (lambda p,m:None)
    if not paths: return []
    started=time.perf_counter()
    # Resolve each entry only once, including aliases on case-insensitive file systems.
    groups={}
    for index,path in enumerate(paths):
        if cancel.is_set(): raise Cancelled()
        groups.setdefault(Path(path).resolve(),[]).append(index)
    rate=Fraction(fps or probe(next(iter(groups)))['fps'])
    lock=threading.Lock()
    completed=0; total=0.; last=0.
    results=[None]*len(paths)
    def work(path):
        indices=groups[path]
        previous=0.
        def update(value,message):
            nonlocal previous,completed,total,last
            with lock:
                value=min(1.,max(previous,value))
                total+=(value-previous)*len(indices)
                if value==1. and previous<1.: completed+=len(indices)
                previous=value
                now=time.monotonic()
                if now-last>.12 or completed==len(paths):
                    last=now
                    progress(1. if completed==len(paths) else min(total/len(paths),1.),f'{completed}/{len(paths)} médias · {message}')
        if cancel.is_set(): raise Cancelled()
        return prepare_media(str(path),rate,update,cancel,quality=quality,defer_audio=defer_audio)
    with ThreadPoolExecutor(max_workers=min(2,len(groups))) as pool:
        futures={pool.submit(work,p):p for p in groups}
        try:
            for future in as_completed(futures):
                item=future.result()
                for index in groups[futures[future]]: results[index]=item
        except Exception:
            cancel.set()
            for future in futures: future.cancel()
            raise
    logging.info('Media batch ready files=%d unique=%d pending=%d elapsed=%.3fs',
                 len(paths),len(groups),sum(bool(item.get('audio_pending')) for item in results),time.perf_counter()-started)
    return results
