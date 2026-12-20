# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import dataclass,replace
import numpy as np
from PySide6.QtCore import QRectF,QSize,Qt
from PySide6.QtGui import QImage,QPainter
from time_warp import video_sample


def canvas_size(state, media):
    if state.second_track is not None:
        # Cache membership only. Library order and the actual dimensions can change in place.
        used = tuple(track.video_keys for track in state.tracks)
        keys = (key for key in media if any(key in sources for sources in used))
    else:
        keys = state.tracks[0].video_keys
    first = next((media[key] for key in keys if key in media and media[key].get('has_video', True)), None)
    return (first['width'], first['height']) if first else (1280, 720)


def frame_layers(state, media, frame, identities=None):
    result = []
    for track in state.tracks:
        if identities is not None and track.info.id not in identities:
            continue
        hit = track.clip_at(frame)
        if hit is None:
            continue
        _, at, segment = hit
        if segment.media is None or segment.muted:
            continue
        info, index = video_sample(media[segment.media], segment, segment.source_frame(frame - at))
        if info.get('has_alpha'):
            info = dict(info, read_alpha=True)
        result.append((track, segment, info, index))
    return result


@dataclass
class LayerFrame:
    layers: tuple
    size: tuple

    def compose(self,geometry_identity=None,geometry=None,show_source=False,exposures=None):
        from clip_geometry import rect_pixels,IDENTITY
        from media import exposure_lut
        width,height=self.size
        target=QImage(width,height,QImage.Format.Format_RGB888); target.fill(Qt.GlobalColor.black)
        painter=QPainter(target); painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        try:
            for track, source, pixels in reversed(self.layers):
                segment = source
                if geometry is not None and track.info.id in (geometry_identity if isinstance(geometry_identity,tuple) else (geometry_identity,)):
                    segment=replace(source,crop=IDENTITY,placement=IDENTITY,rotation=0) if show_source else geometry
                exposure=exposures.get(track.info.id,track.exposure) if exposures else track.exposure
                if exposure:
                    rgb = pixels.copy(order='C')
                    rgb[:,:,:3]=exposure_lut(exposure)[rgb[:,:,:3]]
                else:
                    rgb = np.ascontiguousarray(pixels)
                fmt=QImage.Format.Format_RGBA8888 if rgb.shape[2]==4 else QImage.Format.Format_RGB888
                image=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],fmt)
                base=QImage(width,height,QImage.Format.Format_ARGB32_Premultiplied); base.fill(Qt.GlobalColor.transparent)
                fit=image.size().scaled(QSize(width,height),Qt.AspectRatioMode.KeepAspectRatio)
                p = QPainter(base)
                try:
                    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                    p.drawImage(QRectF((width-fit.width())/2,(height-fit.height())/2,fit.width(),fit.height()),image)
                finally:
                    p.end()
                if segment.crop == IDENTITY:
                    crop = base
                else:
                    x, y, cw, ch = rect_pixels(segment.crop, width, height)
                    crop = base.copy(x, y, min(cw, width - x), min(ch, height - y))
                dx,dy,dw,dh=rect_pixels(segment.placement,width,height)
                fit=crop.size().scaled(QSize(dw,dh),Qt.AspectRatioMode.KeepAspectRatio)
                painter.save()
                painter.translate(width if track.flip_h else 0,height if track.flip_v else 0)
                painter.scale(-1 if track.flip_h else 1,-1 if track.flip_v else 1)
                painter.translate(dx+dw/2,dy+dh/2); painter.rotate(segment.rotation)
                painter.drawImage(QRectF(-fit.width()/2,-fit.height()/2,fit.width(),fit.height()),crop)
                painter.restore()
        finally: painter.end()
        return np.frombuffer(target.bits(),np.uint8).reshape(height,target.bytesPerLine())[:,:width*3].reshape(height,width,3).copy()


def decode_layers(reader,layers,size,cancel):
    decoded=tuple((track,segment,reader.read(media,index,cancel)) for track,segment,media,index in layers)
    # Keep the selected preview resolution; full-size source dimensions define only its aspect ratio.
    width=max((rgb.shape[1] for track,segment,rgb in decoded),default=640)
    width=min(size[0],width); height=max(2,round(width*size[1]/size[0]))
    return LayerFrame(decoded,(width,height))


class MixedPCM:
    def __init__(self,state,media,fps,*,source_keys=None):
        from model import TimelinePCM,sample_at
        self.parts=[]; self.samples=sample_at(state.length,fps)
        try:
            for track in state.tracks:
                if not track.info.audio_enabled:
                    continue
                segments = track.audio
                if source_keys is not None:
                    segments = tuple(s if s.media is None or s.media in source_keys else replace(s, muted=True)
                                     for s in segments)
                self.parts.append(TimelinePCM(segments,media,fps))
        except BaseException:
            self.close(); raise

    def read(self,start,count):
        count=max(0,min(count,self.samples-start))
        output=np.zeros((count,2),np.int32)
        for pcm in self.parts:
            chunk=np.frombuffer(pcm.read(start,count),dtype='<i2').reshape(-1,2)
            output[:len(chunk)]+=chunk
        return np.clip(output,-32768,32767).astype('<i2').tobytes()

    def close(self):
        for pcm in self.parts: pcm.close()
        self.parts.clear()
