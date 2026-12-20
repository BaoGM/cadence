# SPDX-License-Identifier: GPL-3.0-only
from __future__ import annotations
from ui_text import tr
import math
import numpy as np
from PySide6.QtCore import Qt, Signal, QRectF, QPointF, QEvent, QVariantAnimation, QEasingCurve, QSize
from PySide6.QtGui import QColor, QPainter, QPen, QFont, QImage, QPainterPath, QPainterPathStroker, QPolygonF
from PySide6.QtWidgets import QApplication, QWidget, QDoubleSpinBox, QSpinBox, QMenu, QPushButton
from native_render import preview_levels
from model import clip_at, locate, segment_index
from drag import ContinuousDrag
from drawing_timeline import DrawingTimeline
from timeline_drop import ClipDragPreview
from preferences import default_canvas, modifier_name

BG=QColor('#101318'); PANEL=QColor('#191e26'); MUTED=QColor('#8895a7'); TEXT=QColor('#e8edf5'); ACCENT=QColor('#68e0cf')
from studio_transport import TransportButton, VolumeBars

def adjustment_button(label):
    button = QPushButton(tr(label))
    button.setCheckable(True)
    button.setChecked(True)
    button.setCursor(Qt.PointingHandCursor)
    button.setStyleSheet('QPushButton {padding:3px 7px;color:#91a2b0;border:1px solid #394956;border-radius:4px;}'
                         'QPushButton[compact="true"] {padding:3px 2px;}'
                         'QPushButton:checked {background:#233b3e;color:#8ce7da;}'
                         'QPushButton:hover,QPushButton:focus {border-color:#69d9c8;}')
    return button

def paint_frame_number(p,text,area,active=False):
    p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor('#243a3d' if active else '#24303b')); p.drawRoundedRect(area,3,3)
    p.setPen(QColor('#a2e9da' if active else '#b8c3d1')); p.drawText(area,Qt.AlignmentFlag.AlignCenter,text)
    return area

class ScrubMixin:
    def init_scrub(self):
        self.scrubbing=False; self._press=None
        self.setStyleSheet('QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {width:0px;height:0px;border:none;}')
        self.lineEdit().setTextMargins(6,0,6,0)
        self.setKeyboardTracking(False)
        self.lineEdit().installEventFilter(self)
        self.lineEdit().setCursor(Qt.CursorShape.SizeHorCursor)
        self.setToolTip(tr('Cliquer pour saisir · Entrée : valider · Glisser pour régler · Maj : précision'))
    def eventFilter(self,obj,event):
        if obj is self.lineEdit():
            if event.type()==QEvent.Type.MouseButtonPress and event.button()==Qt.MouseButton.LeftButton:
                self.interpretText()
                self._press=event.globalPosition().x(); self._value_drag=ContinuousDrag(event.globalPosition()); self._base=self.value(); self.scrubbing=False
            elif event.type()==QEvent.Type.MouseMove and self._press is not None:
                dx=self._value_drag.move(event.globalPosition()).x()
                if abs(dx)>=3 or self.scrubbing:
                    self.scrubbing=True
                    factor=.1 if event.modifiers()&Qt.KeyboardModifier.ShiftModifier else 1
                    value=self._base+dx/10*self.singleStep()*factor
                    self.setValue(round(value) if isinstance(self,QSpinBox) else value)
                    return True
            elif event.type()==QEvent.Type.MouseButtonRelease and self._press is not None:
                dragged=self.scrubbing; self._press=None; self.scrubbing=False; self._value_drag.finish()
                if dragged: self.editingFinished.emit(); return True
                self.selectAll(); return True
            elif event.type()==QEvent.Type.MouseButtonDblClick:
                if self._press is not None: self._value_drag.finish()
                self._press=None; self.scrubbing=False
                self.selectAll(); return True
        return super().eventFilter(obj,event)

class ScrubDoubleSpinBox(ScrubMixin,QDoubleSpinBox):
    def __init__(self): super().__init__(); self.init_scrub()

class ScrubSpinBox(ScrubMixin,QSpinBox):
    def __init__(self): super().__init__(); self.init_scrub()

def accept_file_copy(event):
    # Accepting a proposed move can tell the drag source to remove the originals.
    paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
    if not paths or not event.possibleActions() & Qt.CopyAction:
        event.ignore()
        return []
    event.setDropAction(Qt.CopyAction)
    event.accept()
    return paths


class Viewer(QWidget):
    presentationChanged=Signal()
    scrub=Signal(int)
    scrubStarted=Signal()
    scrubActiveChanged=Signal(bool)
    fileDropped=Signal(list)
    fullscreenRequested=Signal()
    openRequested=Signal()
    def __init__(self):
        super().__init__(); self.setMinimumSize(160,90); self.setAcceptDrops(True)
        self.layout_pending=False
        self.panel_raster=False
        self.panel_frame=None
        self.reference_rgb=None; self.comparing=False; self.compare_mode='horizontal'; self.compare_opacity=.5; self.compare_gain=1.; self.compare_swapped=False; self.wipe_position=.5; self.wipe_image=None
        self.rgb=None; self.image=None; self.ev=0; self.preview_gamma=0.; self.origin=None; self.base=0; self.position=0; self.scrub_limit=float('inf'); self.loaded=False
        self.gpu_packet=None; self._cpu_preview=None
        self.zoom=1.0; self.pan=QPointF(0,0); self.angle=0.0; self.nav=None; self.controls=default_canvas()
        from preferences import DEFAULT_SCRUB_PIXELS
        self.scrub_pixels=DEFAULT_SCRUB_PIXELS; self.flip_h=False; self.flip_v=False
        from viewer_cursor import ViewerCursor
        self.cursor_guard=ViewerCursor(self)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        from video_surface import attach_surface
        attach_surface(self)
    def update(self,*args):
        if self.layout_pending: return
        super().update(*args)
        if getattr(self,'surface',None) is not None: self.surface.update()
        self.presentationChanged.emit()
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self.surface is not None and not self.panel_raster: self.surface.setGeometry(self.rect())
        self.presentationChanged.emit()
    def showEvent(self,event):
        super().showEvent(event)
        self.cursor_guard.activate()
        if self.graphics_startup is not None: self.graphics_startup.schedule()
    def hideEvent(self,event):
        self.cursor_guard.deactivate(); super().hideEvent(event)
    def set_frame(self,arr):
        from composite_media import LayerFrame
        self.layer_frame=arr if isinstance(arr,LayerFrame) else None
        self.rgb=arr.compose() if self.layer_frame is not None else arr
        self.loaded=True; self.apply_effect()
    def set_exposure(self,ev): self.ev=ev; self.apply_effect()
    def set_gamma_adjustment(self, adjustment):
        if self.preview_gamma == adjustment: return
        self.preview_gamma = adjustment
        self.apply_effect()
    def apply_effect(self):
        if self.rgb is not None:
            signature=(id(self.rgb),id(self.reference_rgb),self.ev,self.preview_gamma,self.flip_h,self.flip_v,self.comparing,self.compare_mode,self.compare_opacity,self.compare_gain,self.compare_swapped,getattr(self,'geometry_segment',None),getattr(self,'geometry_aspect',None),getattr(self,'geometry_source',False))
            signature+=(getattr(self,'layer_geometry_ids',()),tuple(sorted((getattr(self,'layer_exposures',None) or {}).items())))
            if signature==getattr(self,'_effect_signature',None): return
            from clip_geometry import apply_geometry
            from native_render import rgb_image
            if getattr(self,'layer_frame',None) is not None:
                prepared=self.layer_frame.compose(getattr(self,'layer_geometry_ids',()),getattr(self,'geometry_segment',None),
                    getattr(self,'geometry_source',False),getattr(self,'layer_exposures',None))
            else: prepared=apply_geometry(self.rgb,getattr(self,'geometry_segment',None),getattr(self,'geometry_aspect',None),getattr(self,'geometry_source',False))
            comparing=self.comparing and self.reference_rgb is not None
            self.gpu_packet=None; self._cpu_preview=None
            if self.renderer in ('opengl','direct3d') and self.surface is not None and not self.surface.compositor.failed:
                if self.renderer=='direct3d': from native_d3d import prepare
                else: from native_gpu import prepare
                self.gpu_packet=prepare(prepared,self.reference_rgb if comparing else None,
                    ev=self.ev,gamma=self.preview_gamma,mode=self.compare_mode if comparing else 'single',opacity=self.compare_opacity,
                    gain=self.compare_gain,swapped=self.compare_swapped,flip_h=self.flip_h,flip_v=self.flip_v,wipe=self.wipe_position)
            if self.gpu_packet is not None:
                storage=self.gpu_packet[0][0]
                self.image=QImage(storage.data,storage.shape[1],storage.shape[0],storage.strides[0],QImage.Format.Format_RGB888)
                self.wipe_image=None; self._effect_signature=signature; self._effect_sources=(self.rgb,self.reference_rgb)
                self.update(); return
            native_image=rgb_image(prepared,self.reference_rgb if comparing else None,
                ev=self.ev,gamma=self.preview_gamma,mode=self.compare_mode if comparing else 'single',
                opacity=self.compare_opacity,gain=self.compare_gain,swapped=self.compare_swapped,
                flip_h=self.flip_h,flip_v=self.flip_v)
            if native_image is not None:
                self.image=native_image; self.wipe_image=None
                self._effect_signature=signature; self._effect_sources=(self.rgb,self.reference_rgb)
                self.update(); return
            def effect(rgb):
                if self.ev: rgb=preview_levels(self.ev,0.)[rgb]
                if self.flip_h: rgb=rgb[:,::-1]
                if self.flip_v: rgb=rgb[::-1]
                return rgb
            rgb=effect(prepared)
            self.wipe_image=None
            if self.comparing and self.reference_rgb is not None:
                from comparison import compose,fit_reference
                if self.compare_mode=='wipe':
                    other=fit_reference(effect(self.reference_rgb),rgb.shape[1],rgb.shape[0])
                    if self.compare_swapped: rgb,other=other,rgb
                    if self.preview_gamma: other=preview_levels(0.,self.preview_gamma)[other]
                    other=np.ascontiguousarray(other)
                    self.wipe_image=QImage(other.data,other.shape[1],other.shape[0],other.strides[0],QImage.Format.Format_RGB888).copy()
                else: rgb=compose(rgb,effect(self.reference_rgb),self.compare_mode,self.compare_opacity,self.compare_gain,self.compare_swapped)
            if self.preview_gamma: rgb=preview_levels(0.,self.preview_gamma)[rgb]
            rgb=np.ascontiguousarray(rgb)
            self.image=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format.Format_RGB888).copy()
            self._effect_signature=signature; self._effect_sources=(self.rgb,self.reference_rgb)
        self.update()
    def image_size(self):
        size=self.image.size()
        if self.gpu_packet is not None:
            if self.compare_mode=="horizontal" and self.comparing: size.setWidth(size.width()*2)
            elif self.compare_mode=="vertical" and self.comparing: size.setHeight(size.height()*2)
        return size
    def cpu_preview(self):
        if self.gpu_packet is None: return self.image
        if (len(self.gpu_packet[0])==1 and self.gpu_packet[4]
                and not self.gpu_packet[2] and not self.gpu_packet[3]):
            return self.image
        if self._cpu_preview is None or (self.comparing and self.compare_mode=='wipe' and getattr(self,'_cpu_wipe',None)!=self.wipe_position):
            self._cpu_wipe=self.wipe_position
            from native_render import rgb_image
            arrays=self.gpu_packet[0]
            image=rgb_image(arrays[0],arrays[1] if len(arrays)>1 else None,
                ev=self.ev,gamma=self.preview_gamma,mode=self.compare_mode if len(arrays)>1 else 'single',opacity=self.compare_opacity,
                gain=self.compare_gain,swapped=self.compare_swapped,flip_h=self.flip_h,flip_v=self.flip_v)
            if image is None:
                def effect(rgb):
                    if self.ev: rgb=preview_levels(self.ev,0.)[rgb]
                    if self.flip_h: rgb=rgb[:,::-1]
                    if self.flip_v: rgb=rgb[::-1]
                    return rgb
                rgb=effect(arrays[0])
                if len(arrays)>1:
                    from comparison import compose
                    rgb=compose(rgb,effect(arrays[1]),self.compare_mode,self.compare_opacity,self.compare_gain,self.compare_swapped,self.wipe_position)
                if self.preview_gamma: rgb=preview_levels(0.,self.preview_gamma)[rgb]
                rgb=np.ascontiguousarray(rgb)
                image=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format.Format_RGB888).copy()
            self._cpu_preview=image
        return self._cpu_preview
    def clear(self): self.layer_frame=None; self._effect_signature=None; self._effect_sources=None; self.gpu_packet=None; self._cpu_preview=None; self.reference_rgb=None; self.rgb=None; self.image=None; self.loaded=False; self.update()
    def paintEvent(self,event):
        if self.layout_pending or not self.panel_raster and self.renderer in ('opengl','direct3d'): return
        p=QPainter(self)
        try: self.paint_scene(p)
        finally: p.end()
    def paint_scene(self,p,video_draw=None,sample=False,drawing_draw=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if video_draw is None: p.fillRect(self.rect(),QColor('#0c0f14'))
        if self.image:
            size=self.image_size().scaled(self.size(),Qt.AspectRatioMode.KeepAspectRatio)
            area=QRectF((self.width()-size.width())/2,(self.height()-size.height())/2,size.width(),size.height())
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform); p.translate(self.width()/2+self.pan.x(),self.height()/2+self.pan.y()); p.rotate(self.angle); p.scale(self.zoom,self.zoom)
            image_rect=QRectF(-size.width()/2,-size.height()/2,size.width(),size.height())
            if self.gpu_packet is not None: self.gpu_packet.wipe=self.wipe_position
            accelerated=False
            if not sample:
                if video_draw is not None:
                    accelerated=video_draw(p,image_rect)
                elif not self.panel_raster and self.gpu_packet is not None and self.surface is not None:
                    accelerated=self.surface.compositor.paint(p,self.gpu_packet,image_rect)
            if not accelerated:
                frame=self.cpu_preview()
                if self.panel_raster and not sample:
                    key=frame.cacheKey()
                    if self.panel_frame is None or self.panel_frame[0]!=key:
                        self.panel_frame=key,frame.convertToFormat(QImage.Format.Format_RGB32)
                    frame=self.panel_frame[1]
                p.drawImage(image_rect,frame)
            wiping=self.comparing and self.reference_rgb is not None and self.compare_mode=='wipe'
            if wiping:
                area=QRectF(-size.width()/2,-size.height()/2,size.width(),size.height()); x=area.left()+area.width()*self.wipe_position
                if self.wipe_image is not None:
                    p.save(); p.setClipRect(QRectF(x,area.top(),area.right()-x,area.height())); p.drawImage(area,self.wipe_image); p.restore()
            p.save()
            if wiping:
                from wipe import working_area
                p.setClipRect(working_area(area,self.wipe_position,self.compare_swapped),Qt.ClipOperation.IntersectClip)
            if hasattr(self,'draw_controller'): self.draw_controller.paint(p,size,adornments=not sample,layer_draw=drawing_draw,accelerated=accelerated and not sample)
            if not sample and hasattr(self,'geometry_tools'): self.geometry_tools.paint(p,size)
            p.restore()
            if wiping and not sample:
                p.setPen(QPen(QColor('#ffffff'),1.5/self.zoom)); p.drawLine(QPointF(x,area.top()),QPointF(x,area.bottom()))
                self.paint_wipe_handle(p,x)
            if self.comparing and not sample:
                p.resetTransform(); p.setPen(ACCENT); p.setFont(QFont('Segoe UI',10,QFont.Weight.DemiBold))
                first,second=('B','A') if self.compare_swapped else ('A','B')
                text={'horizontal':f'{first}  |  {second}','vertical':f'{first} en haut / {second} en bas','overlay':f'Overlay {first} + {second}','difference':'Différence |A − B|','wipe':f'{first} | {second}', 'front':f'{first} au premier plan'}.get(self.compare_mode,'')
                p.fillRect(QRectF(8,8,260,24),QColor(12,15,20,210)); p.drawText(QRectF(14,8,250,24),Qt.AlignmentFlag.AlignVCenter,tr(text))
        else:
            cx,cy=self.width()/2,self.height()/2
            scale=max(2,math.ceil(self.devicePixelRatioF()*2))
            if getattr(self,'_welcome_scale',None)!=scale:
                self._welcome_scale=scale
                self._welcome_icon=QImage(84*scale,68*scale,QImage.Format.Format_ARGB32_Premultiplied); self._welcome_icon.fill(Qt.GlobalColor.transparent)
                icon=QPainter(self._welcome_icon); icon.setRenderHint(QPainter.RenderHint.Antialiasing); icon.scale(scale,scale)
                icon.setPen(QPen(QColor('#27303b'),1)); icon.setBrush(QColor('#141a22')); icon.drawRoundedRect(QRectF(1,1,82,66),14,14)
                icon.setBrush(ACCENT); icon.setPen(Qt.PenStyle.NoPen)
                path=QPainterPath(); path.moveTo(33,18); path.lineTo(57,34); path.lineTo(33,50); path.closeSubpath(); icon.drawPath(path); icon.end()
            p.setPen(MUTED); p.setFont(QFont('Segoe UI',10))
            caption=tr('Double-cliquez pour ouvrir une vidéo et commencer votre montage.')
            available=QRectF(5,cy+30,self.width()-10,self.height()-cy-33)
            flags=Qt.AlignHCenter|Qt.AlignTop|Qt.TextWordWrap
            caption_fits=p.boundingRect(available,flags,caption).height()<=available.height()
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(QRectF(cx-42,cy-(55 if caption_fits else 34),84,68),self._welcome_icon)
            if caption_fits:
                p.drawText(available,flags,caption)
        if not sample and hasattr(self,'timecode_overlay'): self.timecode_overlay.paint(p)
    def sample_color(self,point):
        if self.image is None or not self.rect().contains(point.toPoint()): return None
        image=QImage(1,1,QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor('#0c0f14')); painter=QPainter(image)
        painter.translate(-math.floor(point.x()),-math.floor(point.y()))
        try: self.paint_scene(painter,sample=True)
        finally: painter.end()
        return image.pixelColor(0,0).name()
    def paint_wipe_handle(self,p,x):
        scale=max(4,math.ceil(self.devicePixelRatioF()*4))
        if getattr(self,'_wipe_handle_scale',None)!=scale:
            self._wipe_handle_scale=scale
            self._wipe_handle=QImage(14*scale,22*scale,QImage.Format.Format_ARGB32_Premultiplied); self._wipe_handle.fill(Qt.GlobalColor.transparent)
            icon=QPainter(self._wipe_handle); icon.setRenderHint(QPainter.RenderHint.Antialiasing); icon.scale(scale,scale)
            icon.setPen(QPen(QColor('#ffffff'),1.5)); icon.setBrush(ACCENT); icon.drawEllipse(QRectF(2,2,10,18)); icon.end()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(QRectF(x-7/self.zoom,-11/self.zoom,14/self.zoom,22/self.zoom),self._wipe_handle)
        handle=getattr(getattr(self,'wipe_interaction',None),'focus_handle',None)
        if handle is not None and handle.hasFocus():
            p.setBrush(Qt.NoBrush); p.setPen(QPen(QColor('#ffcf96'),1.6/self.zoom))
            p.drawRoundedRect(QRectF(x-8/self.zoom,-12/self.zoom,16/self.zoom,24/self.zoom),6/self.zoom,6/self.zoom)
    def reset_view(self): self.zoom=1.0; self.pan=QPointF(0,0); self.angle=0.0; self.update()
    def zoom_by(self,factor): self.zoom=max(.05,min(30,self.zoom*factor)); self.update()
    def wheelEvent(self,e):
        if self.loaded: self.zoom_by(1.2**(e.angleDelta().y()/120)); e.accept()
    def mousePressEvent(self,e):
        if e.button()==Qt.MouseButton.MiddleButton:
            mode=next((name for name,config in self.controls.items() if config['modifiers']==modifier_name(e.modifiers())),None)
            if mode:
                self.nav=(mode,e.position(),QPointF(self.pan),self.angle,self.zoom); self._canvas_drag=ContinuousDrag(e.globalPosition(),'xy' if mode=='pan' else self.controls[mode]['axis'])
            e.accept(); return
        if e.button()==Qt.MouseButton.LeftButton and self.loaded:
            self.scrubStarted.emit(); self.origin=e.position().x(); self.base=self.position; self._video_drag=ContinuousDrag(e.globalPosition())
            self.scrubActiveChanged.emit(True)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
    def mouseMoveEvent(self,e):
        if self.nav:
            mode,start,pan,angle,zoom=self.nav; delta=self._canvas_drag.move(e.globalPosition())
            config=self.controls[mode]; dx=delta.x()*(-1 if config['invert_x'] else 1); dy=delta.y()*(-1 if config['invert_y'] else 1); amount=dx if config['axis']=='x' else dy
            if mode=='rotate': self.angle=angle+amount*.5
            elif mode=='zoom': self.zoom=max(.05,min(30,zoom*math.exp(max(-10,min(10,amount*.008)))))
            else: self.pan=pan+QPointF(dx,dy)
            self.update(); return
        if self.origin is not None:
            divisor=self.scrub_pixels*(3 if e.modifiers()&Qt.KeyboardModifier.ShiftModifier else 1)
            frame = self._video_drag.scrub_frame(e.globalPosition(), self.base, divisor, self.scrub_limit)
            self.scrub.emit(self.base + int(frame - self.base))
    def finish_navigation(self,restore=True):
        if self.nav: self._canvas_drag.finish(restore=restore)
        if self.origin is not None: self._video_drag.finish(restore=restore); self.scrubActiveChanged.emit(False)
        self.nav=None; self.origin=None; self.setCursor(Qt.CursorShape.CrossCursor if getattr(getattr(self,'draw_controller',None),'enabled',False) else Qt.CursorShape.OpenHandCursor)
    def cancel_navigation(self):
        if self.nav:
            _,_,self.pan,self.angle,self.zoom=self.nav
            self.update()
        elif self.origin is None:
            return False
        self.finish_navigation()
        return True
    def mouseReleaseEvent(self,e): self.finish_navigation()
    def setCursor(self,cursor):
        if hasattr(self,'cursor_guard'): self.cursor_guard.set_cursor(cursor)
        else: super().setCursor(cursor)
    def mouseDoubleClickEvent(self,e):
        if not self.loaded: self.openRequested.emit()
        else: self.fullscreenRequested.emit()
    def dragEnterEvent(self,e):
        accept_file_copy(e)
    def dropEvent(self,e):
        paths=accept_file_copy(e)
        if paths: self.fileDropped.emit(paths)

from track_rows import TrackRows, TrackScrollBar


class Timeline(TrackRows,QWidget):
    mediaTrackSelected=Signal(str,str)
    mediaTrackAdded=Signal()
    mediaTrackRemoved=Signal(str)
    mediaTrackReordered=Signal(str,int)
    mediaAudioExpanded=Signal(str,bool)
    mediaAudioEnabled=Signal(str,bool)
    mediaTransferred=Signal(str,str,int,int,int,bool)
    mediaTrimmed=Signal(str,str,int,bool,int,bool)
    trimPreviewChanged=Signal(object)
    mediaEdgeFocused=Signal(int)
    mediaReversed=Signal(str,str,int,bool)
    flowLinkChanged=Signal(str,int,str)
    mediaReferenceRequested=Signal(str)
    cadenceRequested=Signal(int,int)
    scrubStarted=Signal()
    scrubFinished=Signal()
    scrubCancelled=Signal()
    seek=Signal(int)
    selected=Signal(int,int)
    clipsPicked=Signal(object,str,int)
    invertSelectionRequested=Signal()
    selectionDragged=Signal(int,int,int)
    simpleRequested=Signal(bool)
    moved=Signal(int,int,int,str)
    duplicated=Signal(int,int,int)
    deleteRequested=Signal(int,int,str)
    muteRequested=Signal(int,int,str)
    splitRequested=Signal(str)
    deleteMediaRequested=Signal(int,int)
    viewportChanged=Signal()
    unitsChanged=Signal(str)
    drawingMoved=Signal(int,int,int)
    drawingResized=Signal(int,int,int)
    drawingDelete=Signal(int,int)
    drawingKeyAdded=Signal()
    renameMarker=Signal(int)
    markerAdded=Signal(int)
    markerMoved=Signal(int,int)
    markerResized=Signal(int,int,int)
    markersDeleted=Signal(int,int)
    drawingClipboardRequested=Signal(str,int,int)
    def __init__(self):
        super().__init__(); self.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.setFixedHeight(100); self.state=None; self.fps=24; self.media={}; self.anchor=None; self.drag=False; self.wave={}
        self.simple=False; self.selection_track='video'; self.drawing_track=DrawingTimeline(self)
        self._row_padding = {}
        self.track_scroll = TrackScrollBar(self)
        self.track_scroll.valueChanged.connect(self.layout_media_rows)
        self.zoom=1.; self.view_start=0.; self.nav=None; self.hover_x=None; self.hover_point=None; self.transport_hover_x=None; self.external_scrubbing=False
        self.units='frames'; self.gesture=None; self.move_span=None; self.drop_frame=None; self.ghost_x=None; self.animated_x=None; self.linked=True; self.leave_gap=False
        self.drag_animation=QVariantAnimation(self); self.drag_animation.setDuration(110); self.drag_animation.setEasingCurve(QEasingCurve.Type.OutCubic); self.drag_animation.valueChanged.connect(self.animate_drop)
        self.clip_preview=ClipDragPreview(self)
        from timeline_trim import TimelineTrim
        self.clip_trim=TimelineTrim(self)
        from timeline_thumbnails import ClipThumbnails
        self.thumbnails=ClipThumbnails(self)
        from timeline_gestures import MarkerDrag
        self.marker_drag=MarkerDrag(self)
        from marker_popup import MarkerHover
        self.marker_hover=MarkerHover(self)
        self.setMouseTracking(True); self.setToolTip(tr('Glisser : scrub · Maj + glisser : sélectionner · Alt + glisser : déplacer · Alt + Maj + glisser : dupliquer avec le son'))
    def animate_drop(self,value): self.animated_x=float(value); self.update()
    def target_drop(self,x):
        self.snap_drop(self.boundary_for(x),x)
    def snap_drop(self,target,x):
        changed=target!=self.drop_frame
        if changed:
            self.drop_frame=target; end=self.x_for(target)
            self.drag_animation.stop(); self.drag_animation.setStartValue(self.animated_x if self.animated_x is not None else end); self.drag_animation.setEndValue(end); self.drag_animation.start()
        self.ghost_x=x-self.grab_offset
        lifting=self.clip_preview.phase!='lift'
        if lifting: self.clip_preview.lift()
        if changed or lifting: self.clip_preview.describe_target()
        self.update()
    def set_playhead(self, state):
        old = self.state
        self.state = state
        if (self.simple or not old or old.tracks is not state.tracks or not state.length
                or self.anchor is not None or self.clip_trim.plan or self.clip_preview.phase
                or (self.reorder_preview and self.reorder_preview.destination)):
            self.update()
            return
        # The ruler, markers and drawing keys can change away from the cursor.
        # In the media rows only the old and new playhead columns have changed.
        top, width = self.media_top(), self.width()
        origin, scale = self.track_left(), self.track_width() / self.span()
        self.update(0, 0, width, top)
        for position in (old.position, state.position):
            frame = min(position, state.length - 1)
            x = origin + (frame - self.view_start) * scale
            left = max(0, math.floor(x) - 7)
            right = min(width, math.ceil(x + scale) + 7)
            if right > left:
                self.update(left, top, right - left, self.height() - top)

    def set_document(self,state,media,fps):
        if self.clip_trim.plan and (not state or self.clip_trim.plan.track not in state.tracks):
            self.cancel_clip_drag()
        if self.state and not state:
            self.marker_hover.cancel()
        notes_changed=self.state and state and (
            self.state.marker_notes is not state.marker_notes or self.state.marker_styles is not state.marker_styles)
        if self.clip_preview.phase=='land' and (state is not self.state or self.simple!=self._land_simple):
            self.clip_preview.clear()
        if not state or not state.selection or self.state is None or self.state.tracks!=state.tracks:
            self.clip_anchor=None
        self.state=state; self.sync_media_rows(); self.media=media; self.fps=float(fps); self.clamp_view(); self.update()
        if notes_changed: self.marker_hover.update_comment()
    def set_units(self,units):
        self.units=units; self.update(); self.unitsChanged.emit(units)
    def install_scrub_band(self,band):
        from timeline_gestures import BandScrub
        self.band_scrub=BandScrub(self,band)
    def tick_label(self,frame):
        if self.units=='frames': return str(frame)
        ms=round(frame/self.fps*1000)
        return f'{ms//60000:02}:{ms//1000%60:02}.{ms%1000:03}'
    def view_length(self): return self.clip_trim.visible_length(self.state.length) if self.state else 1
    def span(self): return max(1,self.view_length()/self.zoom)
    def ensure_visible(self,frame):
        if not self.state or self.zoom<=1: return
        span=self.span()
        if frame<self.view_start or frame>=self.view_start+span:
            self.view_start=frame-span*.1 if frame>=self.view_start+span else frame-span*.9
            self.clamp_view(); self.update()
    def clamp_view(self): self.view_start=max(0,min(self.view_start,max(0,self.view_length()-self.span()))); self.viewportChanged.emit()
    def reset_view(self): self.zoom=1.; self.view_start=0.; self.clamp_view(); self.update()
    def track_y(self,track): return self.media_track_y(track)
    def showEvent(self,event):
        super().showEvent(event)
        host=self.window()
        if host is not self: host.installEventFilter(self)
    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.position_track_scroll()
    def eventFilter(self,watched,event):
        if event.type()==QEvent.Type.Resize and watched is self.window() and self.state and not self.simple:
            self.layout_media_rows()
        return super().eventFilter(watched,event)
    def track_rect(self,track):
        height=self.video_height(self.active_media)-6 if track=='video' else self.audio_height-3
        return QRectF(self.track_left(),self.track_y(track),self.track_width(),height)
    def simple_track_rect(self): return QRectF(self.track_left(),self.media_top()+1,self.track_width(),17)
    def track_header_width(self): return min(163 if self.width()>1000 else 139 if self.width()>760 else 126, max(22,self.width()//3))
    def track_left(self): return self.track_header_width() + (6 if self.simple else 0)
    def track_right(self):
        margin=40 if self.units=='time' else 32
        return max(self.track_left()+1,self.width()-margin)
    def track_width(self): return max(1,self.track_right()-self.track_left())
    def raw_frame(self,x):
        frame=self.view_start+(x-self.track_left())/self.track_width()*self.span()
        boundary=round(frame)
        return float(boundary) if abs(frame-boundary)<1e-9 else frame
    def x_for(self,frame): return self.track_left()+(frame-self.view_start)/self.span()*self.track_width()
    def frame_for(self,x): return max(0,min(self.state.length-1,int(self.raw_frame(x))))
    def hover_position(self):
        return self.transport_hover_x if self.transport_hover_x is not None else self.hover_x
    def hover_frame(self):
        x=self.hover_position()
        if x is None or not self.state or not self.state.length or self.anchor is not None or self.nav or self.drawing_track.mode: return None
        if self.clip_trim.frame is not None: return None
        if not self.track_left()<=x<=self.track_right(): return None
        return self.frame_for(x)
    def set_external_scrubbing(self,active): self.external_scrubbing=active; self.update()
    def frame_indicator(self):
        if not self.state or not self.state.length or self.nav: return None
        if self.external_scrubbing:
            frame=max(0,min(self.state.position,self.state.length-1))
        elif self.gesture in ('scrub','select') or self.drawing_track.mode in ('scrub','select'):
            frame=self.range_frame
        else:
            frame=self.hover_frame()
            return (frame,self.hover_position()) if frame is not None else None
        return frame,self.x_for(frame)
    def frame_readouts(self,metrics):
        if not self.state or not self.state.length: return []
        current=min(self.state.position,self.view_length()-1)
        current_x=self.x_for(self.state.position)
        entries=[]
        def add(frame,x,active):
            text=self.tick_label(frame); width=metrics.horizontalAdvance(text)+10
            left=max(self.track_header_width()+1,min(x-width/2,self.width()-width-1))
            area=QRectF(left,self.ruler_y()+1,width,metrics.height()+2)
            if not entries or not entries[0][1].adjusted(-4,0,4,0).intersects(area):
                entries.append((text,area,active))
        if self.track_left()<=current_x<=self.track_right(): add(current,current_x,True)
        hover=self.frame_indicator()
        if hover is not None and hover[0]!=current: add(*hover,False)
        return entries
    def paint_frame_indicator(self,p,readouts=None):
        from timeline_skin import font
        p.save(); p.setFont(font(10,True)); p.setClipping(False)
        for text,area,active in self.frame_readouts(p.fontMetrics()) if readouts is None else readouts:
            paint_frame_number(p,text,area,active=active)
        p.restore()
    def paint_current_highlight(self,p,bar_path=None):
        if not self.state or not self.state.length: return
        frame=max(0,min(self.state.position,self.view_length()-1))
        left=self.track_left(); right=left+self.track_width(); x=self.x_for(frame)
        if not left<=x<=right: return
        width=max(3,self.x_for(frame+1)-x)
        bar=self.simple_track_rect()
        y,h=(bar.top(),bar.height()) if self.simple else (self.media_top(),self.height()-self.media_top())
        p.save(); p.setClipRect(QRectF(left,y,right-left,h))
        if bar_path is not None: p.setClipPath(bar_path,Qt.ClipOperation.IntersectClip)
        p.fillRect(QRectF(x,y,width,h),QColor(255,255,255,125 if getattr(self,'simple',False) else 65)); p.restore()
    def paint_hover_highlight(self,p,bar_path=None):
        frame=self.hover_frame()
        if frame is None or self.external_scrubbing: return
        left=self.track_left(); right=left+self.track_width()
        x1=max(left,self.x_for(frame)); x2=min(right,max(x1+1,self.x_for(frame+1)))
        if x2<=x1: return
        bar=self.simple_track_rect()
        y,h=(bar.top(),bar.height()) if self.simple else (self.media_top(),max(1,self.height()-self.media_top()))
        p.save(); p.setClipRect(QRectF(left,y,right-left,h))
        if bar_path is not None: p.setClipPath(bar_path,Qt.ClipOperation.IntersectClip)
        p.fillRect(QRectF(x1,y,x2-x1,h),QColor(218,249,245,76)); p.restore()
    def leaveEvent(self,event):
        self.hover_marker=None; self.hover_point=None; self.drawing_track.hover_handle=None
        self.hover_x=None; self.update(); super().leaveEvent(event)
    def wheelEvent(self,e):
        if (not self.track_scroll.isHidden() and e.position().x() < self.track_left()
                and e.position().y() >= self.media_top()):
            self.track_scroll.wheelEvent(e)
            return
        if not self.state or not self.state.length: return
        before=self.raw_frame(e.position().x()); ratio=(e.position().x()-self.track_left())/self.track_width()
        self.zoom=max(1,min(max(1,self.state.length/2),self.zoom*1.3**(e.angleDelta().y()/120)))
        self.view_start=before-ratio*self.span(); self.clamp_view(); self.update(); e.accept()
    def ruler_steps(self):
        import math
        def nice(value):
            power=10**max(0,math.floor(math.log10(max(1,value))))
            return next(m*power for m in (1,2,5,10) if m*power>=value)
        pixels=self.track_width()/max(1,self.span())
        minor=nice(10/max(.000001,pixels))
        major=minor*nice(90/max(.000001,pixels*minor))
        return minor,major
    def selection_label(self):
        if not self.state or not self.state.selection: return ''
        from studio_chrome import frame_clock
        length=sum(b-a for a,b in self.state.selection_ranges())
        unit=tr('image') if length==1 else tr('images')
        return f'{length} {unit} · {frame_clock(length,self.fps)}'
    def paint_selection_label(self,p):
        if not self.state or not self.state.selection: return
        from timeline_skin import font, label
        right=min(self.track_left(),getattr(self,'ruler_text_left',self.track_left()))
        area=QRectF(4,self.ruler_y()+1,right-8,self.ruler_height()-2)
        p.save(); p.setPen(Qt.NoPen); p.setBrush(QColor('#244548')); p.drawRoundedRect(area,3,3)
        p.setFont(font(11,True))
        text=self.selection_label()
        if p.fontMetrics().horizontalAdvance(text)<=area.width()-6:
            label(p,area,text,'#adfff2',11,True,align=Qt.AlignCenter)
        else:
            count, duration=text.split(' · ')
            label(p,QRectF(area.x(),area.y(),area.width(),12),count,'#adfff2',10,True,True,Qt.AlignCenter)
            label(p,QRectF(area.x(),area.y()+12,area.width(),12),duration,'#d1ece8',10,True,align=Qt.AlignCenter)
        p.restore()
    def media_boundaries(self):
        if not self.state: return []
        positions=[]; last=None
        for _,at,segment in segment_index.visible(self.active_media.segments,self.view_start,self.view_start+self.span()):
            x=self.x_for(at)
            if at and self.track_left()<x<self.track_right() and (last is None or x-last>=3):
                positions.append(x); last=x
        return positions
    def simple_media_path(self):
        bar=self.simple_track_rect(); path=QPainterPath()
        edges=[bar.left(),*self.media_boundaries(),bar.right()]
        for i,(left,right) in enumerate(zip(edges,edges[1:])):
            start=left+(1 if i else 0); end=right-(1 if i<len(edges)-2 else 0)
            if end>start: path.addRoundedRect(QRectF(start,bar.top(),end-start,bar.height()),4,4)
        return path
    def paintEvent(self,e):
        from timeline_skin import paint
        painter=QPainter(self)
        try:
            paint(self,painter,e.region())
            self.clip_trim.paint(painter)
            if getattr(self,'reorder_line',None) is not None:
                painter.fillRect(0,self.reorder_line,self.width(),2,QColor('#68e0cf'))
        finally:
            painter.end()
    def context_target(self,x,y,use_selection=True):
        self.activate_media_row(y)
        if not self.state or not self.state.length: return None
        if getattr(self,'simple',False): track='video'
        elif self.track_y('video')-3<=y<self.track_y('audio')-3: track='video'
        elif self.active_media.info.audio_expanded and self.track_y('audio')-3<=y<self.track_y('audio')+self.audio_height-3: track='audio'
        else: return None
        frame=self.frame_for(x)
        span=self.media_span_at(frame,track,use_selection)
        if span: return (*span,track)
    def media_span_at(self,frame,track,use_selection=True):
        media=self.active_media
        if use_selection:
            span=self.state.selected_range_at(frame,media.info.id)
            if span: return span
        hit=clip_at(media.segments if track=='video' else media.audio,frame)
        if hit:
            _,start,segment=hit
            end=start+segment.length
            if use_selection and self.state.selected_clips:
                for a,b in self.state.selection_ranges(media.info.id):
                    if b<=frame: start=max(start,b)
                    elif frame<a:
                        end=min(end,a)
                        break
            return start,end
    def contextMenuEvent(self,event):
        menu=self.context_menu(event.pos()); menu.exec(event.globalPos()); menu.deleteLater()
    def add_timeline_mode(self,menu):
        action=menu.addAction(tr('Timeline simplifiée')); action.setData('timeline_simple'); action.setCheckable(True); action.setChecked(getattr(self,'simple',False))
        action.triggered.connect(lambda checked:self.simpleRequested.emit(checked))
    def add_units(self,menu):
        for title,units in [('Timecode','time'),('Frames','frames')]:
            action=menu.addAction(tr(title)); action.setData('units_'+units); action.setCheckable(True); action.setChecked(self.units==units)
            action.triggered.connect(lambda checked=False,u=units:self.set_units(u))
    def context_menu(self,pos):
        from timeline_skin import marker_at
        menu=self.timeline_context_menu(pos)
        marker=marker_at(self,pos)
        if marker:
            from PySide6.QtGui import QAction
            action=QAction(tr('Renommer le marqueur…'),menu)
            action.setData('rename_marker')
            action.triggered.connect(lambda checked=False:self.renameMarker.emit(marker[0]))
            first=next(iter(menu.actions()),None)
            menu.insertAction(first,action)
            menu.insertSeparator(first)
        return menu
    def timeline_context_menu(self,pos):
        header=self.media_header_menu(pos)
        if header is not None: return header
        if pos.y()<self.media_top() and self.state and self.state.length:
            return self.drawing_track.context_menu(pos.x())
        menu=QMenu(tr(self))
        target=self.context_target(pos.x(),pos.y())
        options=QMenu(tr('Affichage de la timeline'),menu) if target else menu
        self.add_units(options); options.addSeparator(); self.add_timeline_mode(options)
        if not target: menu.addSeparator()
        action=menu.addAction(tr('Inverser la sélection'))
        action.setData('invert_selection')
        action.setEnabled(bool(self.state and self.state.length))
        action.triggered.connect(self.invertSelectionRequested.emit)
        menu.addSeparator()
        if target is None: self.add_annotation_actions(menu,pos.x()); return menu
        a,b,track=target
        self.add_media_audio_action(menu,self.active_media)
        menu.addSeparator()
        remove=QMenu(tr('Supprimer'),menu)
        for target_track,title in [('video','Supprimer la vidéo'),('audio','Supprimer l’audio')]:
            action=remove.addAction(tr(title))
            action.triggered.connect(lambda checked=False,t=target_track:self.deleteRequested.emit(a,b,t))
        remove.addSeparator()
        action=remove.addAction(tr('Supprimer le média')); action.triggered.connect(lambda:self.deleteMediaRequested.emit(a,b))
        frame=self.frame_for(pos.x())
        current=self.active_media
        hit=clip_at(current.audio if track=='audio' else current.segments,frame)
        if hit:
            _,da,segment=hit
            db=da+segment.length
            key=locate(current.segments,da)[0]
            action=menu.addAction(tr('Changer la cadence…')); action.setEnabled(key is not None and self.media.get(key,{}).get('has_video',True)); action.triggered.connect(lambda:self.cadenceRequested.emit(da,db))
            action=menu.addAction(tr('Dupliquer le média')); action.setEnabled(segment.media is not None); action.triggered.connect(lambda:self.duplicated.emit(da,db,-1))
            if segment.media is not None:
                if track == 'video':
                    from flow_link import add_flow_menu
                    add_flow_menu(menu, self, current.info.id, frame, segment)
                action=menu.addAction(tr('Lecture inversée'))
                action.setData('reverse_clip'); action.setCheckable(True); action.setChecked(segment.reversed)
                action.triggered.connect(lambda:self.mediaReversed.emit(current.info.id,track,frame,self.linked))
        menu.addSeparator()
        action=menu.addAction(tr('Désactiver / Activer '+('la vidéo' if track=='video' else 'l’audio'))); action.triggered.connect(lambda:self.muteRequested.emit(a,b,track))
        action=menu.addAction(tr('Scinder')); action.triggered.connect(lambda:self.splitRequested.emit(track))
        menu.addSeparator()
        self.add_marker_actions(menu,pos.x())
        keys=menu.addMenu(tr('Dessins'))
        self.drawing_track.add_clipboard_actions(keys,pos.x())
        keys.setEnabled(any(a.isEnabled() and not a.isSeparator() for a in keys.actions()))
        menu.addSeparator()
        menu.addMenu(remove)
        menu.addMenu(options)
        return menu
    def add_annotation_actions(self,menu,x):
        self.add_marker_actions(menu,x)
        if menu.actions() and not menu.actions()[-1].isSeparator(): menu.addSeparator()
        if self.state and self.state.length:
            self.drawing_track.add_clipboard_actions(menu,x)
        else:
            action=menu.addAction(tr('Supprimer les clés'))
            action.setData('delete_keys'); action.setEnabled(False)

    def add_marker_actions(self,menu,x):
        available=bool(self.state and self.state.length)
        frame=min(self.frame_for(x),self.state.length-1) if available else 0; selection=self.state.selection if available else None
        selected_range=self.state.selected_range_at(frame) if selection else None
        a,b=selected_range or (frame,frame+1)
        if menu.actions() and not menu.actions()[-1].isSeparator(): menu.addSeparator()
        action=menu.addAction(tr('Ajouter un marqueur')); action.setData('add_marker'); action.setEnabled(bool(available and (selection or frame not in self.state.frame_markers))); action.triggered.connect(lambda:self.markerAdded.emit(frame))
        action=menu.addAction(tr('Supprimer les marqueurs')); action.setData('delete_markers'); action.setEnabled(available and any(a<=f<b for f in self.state.frame_markers)); action.triggered.connect(lambda:self.markersDeleted.emit(a,b))

    def boundary_for(self,x):
        frame=max(0,min(self.state.length,round(self.raw_frame(x)))); at=0
        audio=self.move_span and self.move_span[2]=='audio' and not self.linked and self.gesture!='copy'
        for seg in (self.active_media.audio if audio else self.active_media.segments):
            end=at+seg.length
            if at<frame<end and seg.media is not None: return at if frame-at<=end-frame else end
            at=end
        return frame
    def begin_range_drag(self,frame):
        self.range_anchor=frame; self.range_frame=frame; self.range_selecting=False; self.range_active=False
    def update_range_drag(self,frame,modifiers):
        if not self.range_active:
            self.range_active=True; self.scrubStarted.emit()
        selecting=bool(modifiers&Qt.KeyboardModifier.ShiftModifier)
        if selecting and not self.range_selecting: self.range_anchor=self.range_frame
        self.range_frame=frame; self.range_selecting=selecting
        if selecting: self.selectionDragged.emit(min(frame,self.range_anchor),max(frame,self.range_anchor)+1,frame)
        else: self.seek.emit(frame)
        return 'select' if selecting else 'scrub'
    def finish_range_drag(self):
        if getattr(self,'range_active',False):
            self.range_active=False; self.scrubFinished.emit()
    def range_key_event(self,e,pressed):
        if e.key()!=Qt.Key.Key_Shift or self.anchor is None or self.gesture not in ('scrub','select'): return False
        if not e.isAutoRepeat():
            modifiers=e.modifiers()|Qt.KeyboardModifier.ShiftModifier if pressed else e.modifiers()&~Qt.KeyboardModifier.ShiftModifier
            self.gesture=self.update_range_drag(self.range_frame,modifiers)
        e.accept(); return True
    def keyPressEvent(self,e):
        if e.key()==Qt.Key.Key_Escape and self.gesture in ('move','copy','transfer','trim'):
            self.cancel_clip_drag(); e.accept(); return
        if not self.range_key_event(e,True): super().keyPressEvent(e)
    def event(self,e):
        if e.type()==QEvent.Type.ToolTip:
            from html import escape
            from PySide6.QtWidgets import QToolTip
            from timeline_skin import marker_at
            marker=marker_at(self,e.pos())
            if marker:
                if self.marker_hover.enabled and self.marker_hover.comment(marker[0]):
                    e.accept()
                    return True
                text=escape(' · '.join(filter(None,(marker[1],self.tick_label(marker[0])))))
                QToolTip.showText(e.globalPos(),'<span>'+text+'</span>',self)
                return True
        if getattr(self,'media_title_drag',None):
            if e.type() in (QEvent.WindowDeactivate,QEvent.Hide,QEvent.UngrabMouse):
                self.stop_track_drag()
            elif e.type() in (QEvent.ShortcutOverride,QEvent.KeyPress) and e.key()==Qt.Key_Escape:
                if e.type()==QEvent.KeyPress: self.stop_track_drag()
                e.accept(); return True
        if getattr(self,'gesture',None) in ('scrub','select') and e.type() in (QEvent.WindowDeactivate,QEvent.Hide,QEvent.UngrabMouse):
            self.cancel_clip_drag()
        if getattr(self,'gesture',None) in ('move','copy','transfer','trim'):
            if e.type()==QEvent.Type.ShortcutOverride and e.key()==Qt.Key.Key_Escape:
                e.accept(); return True
            if e.type() in (QEvent.Type.WindowDeactivate,QEvent.Type.Hide,QEvent.Type.FocusOut):
                self.cancel_clip_drag()
        return super().event(e)
    def cancel_clip_drag(self):
        self._timeline_drag.finish()
        self.clear_clip_drag()
    def cancel_pointer_edit(self):
        if self.marker_drag.source is not None:
            self.marker_drag.finish()
        elif self.drawing_track.mode:
            if self.range_active: self.scrubCancelled.emit()
            self.drawing_track.cancel()
        elif getattr(self,'media_title_drag',None) is not None:
            self.stop_track_drag()
        elif self.nav:
            self.view_start=self.nav[1]; self.nav=None
            self._timeline_drag.finish(); self.clamp_view(); self.update()
        elif self.anchor is not None:
            if getattr(self,'range_active',False): self.scrubCancelled.emit()
            self.cancel_clip_drag()
        elif getattr(self,'band_scrub',None) and self.band_scrub.pressed is not None:
            self.band_scrub.pressed=None
            self.scrubCancelled.emit(); self.finish_range_drag()
        else:
            return False
        return True
    playlist_panel = None
    playlist_spans = None

    def playlist_pointer(self, event, release=False):
        if not self.playlist_spans or self.gesture not in ('move', 'transfer'):
            return False
        panel = self.playlist_panel
        point = event.globalPosition().toPoint()
        # Preserve horizontal drags past the screen edge while the pointer stays on the track.
        outside = not 0 <= event.position().y() < self.height()
        valid = (event.modifiers() == Qt.AltModifier and (release or event.buttons() & Qt.LeftButton)
                 and panel.accepts_timeline_clip(point))
        if release:
            if not valid and not outside:
                return False
            spans = self.playlist_spans
            self.cancel_clip_drag()
            if valid:
                panel.append_timeline_spans(*spans)
            return True
        if valid or not panel.clip_border.isHidden():
            panel.show_clip_target(bool(valid))
            if valid: self.setCursor(Qt.DragCopyCursor)
            else: self.unsetCursor()
        return valid or outside

    def clear_clip_drag(self,restore_preview=True):
        if self.playlist_spans:
            self.playlist_spans = None
            self.playlist_panel.show_clip_target(False)
            self.unsetCursor()
        if self.clip_trim.plan:
            self.clip_trim.plan=None
            if restore_preview: self.view_start=self.clip_trim.original_view
            self.clip_trim.clear_preview(restore_preview)
            self.clamp_view()
            self.unsetCursor()
            self.update()
        self.cross_origin=None; self.cross_target=None; self.anchor=None; self.gesture=None
        self.move_span=None; self.drop_frame=None; self.ghost_x=None; self.animated_x=None
        self.drag_animation.stop(); self.clip_preview.clear(); self.finish_range_drag()
    def keyReleaseEvent(self,e):
        if e.key()==Qt.Key_Alt and not e.isAutoRepeat() and self.playlist_spans and not self.playlist_panel.clip_border.isHidden():
            self.cancel_clip_drag(); e.accept(); return
        if e.key()==Qt.Key_Control and not e.isAutoRepeat() and self.clip_trim.plan:
            self.cancel_clip_drag(); e.accept(); return
        if not self.range_key_event(e,False): super().keyReleaseEvent(e)
    def begin_pointer_drag(self,e):
        self.setFocus()
        self.anchor=self.frame_for(e.position().x())
        self.drag_frame=self.raw_frame(e.position().x())
        self.drag_scale=self.span()/self.track_width()
        self._timeline_drag=ContinuousDrag(e.globalPosition())
    def mousePressEvent(self,e):
        self._ctrl_snapshot=None
        if e.button()==Qt.LeftButton and self.state and e.modifiers() in (Qt.ControlModifier,Qt.ControlModifier|Qt.ShiftModifier):
            self._ctrl_snapshot=(e.position(),e.modifiers(),self.selected_clip_spans())
            if e.modifiers()&Qt.ShiftModifier and (self.simple_track_rect().contains(e.position()) if self.simple else self.media_row_at(e.position().y()) is not None):
                e.accept(); return
            if self.clip_trim.start(e): return
        if self.toggle_media_selection(e): return
        if self.press_media_title(e): return
        self.activate_media_row(e.position().y())
        if e.button()==Qt.MouseButton.MiddleButton and e.modifiers()&Qt.KeyboardModifier.ControlModifier:
            self.nav=(e.position().x(),self.view_start); self._timeline_drag=ContinuousDrag(e.globalPosition()); self.drag_scale=self.span()/self.track_width(); e.accept(); return
        if not self.state or not self.state.length or e.button()!=Qt.MouseButton.LeftButton: return
        self.begin_pointer_drag(e)
        frame=self.anchor
        self.begin_cross_drag(e)
        if e.modifiers()&Qt.KeyboardModifier.AltModifier and e.modifiers()&Qt.KeyboardModifier.ShiftModifier:
            target=self.context_target(e.position().x(),e.position().y(),False)
            if not target: self.anchor=None; return
            a,b,track=target
            if locate(self.active_media.audio if track=='audio' else self.active_media.segments,a)[0] is None: self.anchor=None; return
            self.gesture='copy'; self.copy_origin=e.position(); self.move_span=target; self.grab_offset=e.position().x()-self.x_for(a); self.target_drop(e.position().x())
        elif e.modifiers()&Qt.KeyboardModifier.AltModifier:
            track='audio' if not self.simple and self.active_media.info.audio_expanded and e.position().y()>=self.track_y('audio')-4 else 'video'
            span=self.media_span_at(frame,track)
            if span is None: self.anchor=None; return
            if self.playlist_panel and e.modifiers()==Qt.AltModifier and track=='video':
                on_row = (self.simple_track_rect().contains(e.position()) if self.simple
                          else self.media_row_at(e.position().y()) is not None)
                if on_row and e.position().x() >= self.track_left() and locate(self.active_media.segments,frame)[0] is not None:
                    ranges = self.state.selection_ranges(self.active_media.info.id) if self.state.selected_clips else ()
                    self.playlist_spans = (self.active_media.segments, ranges if span in ranges else (span,))
            self.gesture='move'; self.move_span=(*span,track); self.grab_offset=e.position().x()-self.x_for(span[0]); self.target_drop(e.position().x())
        else:
            self.begin_range_drag(frame); self.gesture=self.update_range_drag(frame,e.modifiers())
    def mouseMoveEvent(self,e):
        if self.clip_trim.plan:
            self.clip_trim.move(e); return
        if getattr(self,'media_title_drag',None) is not None:
            self.move_track_drag(e); return
        if self.nav:
            self.view_start=self.nav[1]-self._timeline_drag.move(e.globalPosition()).x()*self.drag_scale; self.clamp_view(); self.update(); return
        from timeline_skin import marker_at, marker_grip_at
        self.hover_point=e.position()
        marker=marker_at(self,e.position(),include_range=e.modifiers()==Qt.ControlModifier)
        grip=marker_grip_at(self,e.position()) if not e.buttons() and e.modifiers()==Qt.ControlModifier else None
        if not e.buttons(): self.marker_hover.hover(marker,e.position())
        self.hover_marker=marker[0] if marker else None
        edge = self.clip_trim.hit(e.position()) if not (marker or grip or e.buttons()) and e.modifiers() in (Qt.NoModifier,Qt.ControlModifier) else None
        if grip: self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif marker: self.setCursor(Qt.CursorShape.OpenHandCursor if e.modifiers()==Qt.ControlModifier else Qt.CursorShape.PointingHandCursor)
        elif edge: self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.hover_x=e.position().x()
        if self.anchor is None: self.update(); return
        if self.playlist_pointer(e): return
        if self.gesture in ('scrub', 'select'):
            # Windows may deliver the first hover before the release reaches this widget.
            if not e.buttons() & Qt.LeftButton:
                self.cancel_clip_drag()
                return
            raw = self._timeline_drag.scrub_frame(e.globalPosition(), self.drag_frame, 1/self.drag_scale, self.state.length-1)
        else:
            raw=max(0,min(self.state.length,self.drag_frame+self._timeline_drag.move(e.globalPosition()).x()*self.drag_scale))
        frame=min(self.state.length-1,int(raw)); self.ensure_visible(frame)
        if self.update_cross_drag(e,self.x_for(raw)): return
        if self.gesture in ('select','scrub'): self.gesture=self.update_range_drag(frame,e.modifiers())
        elif self.gesture in ('move','copy'): self.target_drop(self.x_for(raw))
    def mouseReleaseEvent(self,e):
        if e.button() not in (Qt.MouseButton.LeftButton,Qt.MouseButton.MiddleButton): return
        if self.clip_trim.plan and e.button()==Qt.LeftButton:
            self.clip_trim.release(e); return
        if self.release_media_title(e): return
        if e.button()==Qt.LeftButton and self.playlist_pointer(e,release=True): return
        drag=getattr(self,'_timeline_drag',None)
        if getattr(self,'cross_origin',None) and not e.modifiers() & Qt.AltModifier:
            if drag: drag.finish()
            self.clear_clip_drag()
            return
        if (drag and getattr(self,'cross_origin',None) and self.gesture in ('scrub','move','copy','transfer')
                and drag.last!=e.globalPosition()):
            self.mouseMoveEvent(e)
        if drag: drag.finish()
        self.nav=None
        span=self.move_span
        dropping=(self.gesture in ('move','copy','transfer') and span and
                  (self.gesture=='transfer' and self.cross_target or drag and drag.total.manhattanLength()>=4))
        if not dropping:
            if self.gesture is not None: self.clear_clip_drag()
            return
        original=self.state; release_rect=self.clip_preview.current_rect()
        target=getattr(self,'cross_target',None) or self.active_media.info.id
        if self.gesture=='transfer' and self.cross_target and self.cross_origin:
            source,a,b=self.cross_origin
            self.mediaTransferred.emit(source,self.cross_target,a,b,self.drop_frame,self.cross_copy)
        elif self.gesture in ('move','copy') and self.move_span:
            a,b,track=self.move_span
            if self.gesture=='copy':
                self.duplicated.emit(a,b,self.drop_frame)
            else: self.moved.emit(a,b,self.drop_frame,track)
        self.clear_clip_drag()
        if self.state is not original:
            self._land_simple=self.simple
            self.clip_preview.land(release_rect,self.state.position,target)

    def mouseDoubleClickEvent(self,e):
        modifier=e.modifiers()
        if e.button()!=Qt.MouseButton.LeftButton or modifier not in (Qt.NoModifier,Qt.ShiftModifier,Qt.ControlModifier,Qt.ControlModifier|Qt.ShiftModifier):
            return super().mouseDoubleClickEvent(e)
        self.clip_click(e,modifier)

    def selected_clip_spans(self):
        if not self.state or not self.state.selection: return ()
        if self.state.selected_clips: return self.state.selected_clips
        identities=getattr(self,'selected_media_ids',(self.active_media.info.id,))
        return tuple((identity,*self.state.selection) for identity in identities)

    def clip_click(self,e,modifier):
        if self.simple:
            on_strip=self.simple_track_rect().contains(e.position())
            on_title=e.position().x()<self.track_left() and self.media_top()<=e.position().y()<self.height()
            if not on_strip and not (on_title and modifier==Qt.ShiftModifier): return
            media=self.active_media; track='video'
        else:
            media=self.media_row_at(e.position().y())
            if media is None: return
            top=next(y for row,y,height in self.media_rows() if row.info.id==media.info.id)
            track='audio' if media.info.audio_expanded and e.position().y()>=top-3+self.video_height(media) else 'video'
            if e.position().x()<self.track_left() and modifier==Qt.NoModifier:
                if 23<=e.position().x()<self.media_header_right()-30:
                    self.mediaAudioExpanded.emit(media.info.id,not media.info.audio_expanded)
                self.stop_track_drag(); e.accept(); return
        if not media.length: return
        frame=self.raw_frame(e.position().x())
        a,b=0,media.length
        if modifier!=Qt.ShiftModifier:
            if not self.simple and e.position().x()<self.track_left(): return
            at=0
            for segment in (media.audio if track=='audio' else media.segments):
                end=at+segment.length
                if at<=frame<end and segment.media is not None:
                    a,b=at,end; break
                at=end
            else:
                e.accept(); return
        key=(media.info.id,a,b)
        spans=self.selected_clip_spans()
        snapshot=getattr(self,'_ctrl_snapshot',None)
        self._ctrl_snapshot=None
        if snapshot and snapshot[1]==modifier and (snapshot[0]-e.position()).manhattanLength()<=QApplication.startDragDistance():
            spans=snapshot[2]
        ranges=list(spans) if modifier&Qt.ControlModifier else []
        anchor=getattr(self,'clip_anchor',None)
        if modifier==Qt.ControlModifier:
            spans=sorted((left,right) for identity,left,right in ranges if identity==media.info.id)
            covered=a
            for left,right in spans:
                if left>covered: break
                covered=max(covered,right)
            remaining=[]
            for identity,left,right in ranges:
                if identity!=media.info.id or right<=a or b<=left:
                    remaining.append((identity,left,right))
                else:
                    if left<a: remaining.append((identity,left,a))
                    if b<right: remaining.append((identity,b,right))
            ranges=remaining
            if covered<b:
                ranges.append(key)
                self.clip_anchor=(media.info.id,track,a)
            elif anchor==(media.info.id,track,a): self.clip_anchor=None
        elif modifier==(Qt.ControlModifier|Qt.ShiftModifier):
            if anchor and anchor[:2]==(media.info.id,track):
                origin=anchor[2]
            else:
                origin=next((start for identity,start,end in ranges if identity==media.info.id),self.state.position)
                self.clip_anchor=(media.info.id,track,origin)
            left,right=min(origin,a),max(origin+1,b)
            at=0
            for segment in (media.audio if track=='audio' else media.segments):
                end=at+segment.length
                if at>=right: break
                if end>left and segment.media is not None: ranges.append((media.info.id,at,end))
                at=end
            merged=[]
            for identity,start,end in sorted(set(ranges)):
                if merged and merged[-1][0]==identity and start<merged[-1][2]:
                    merged[-1]=(identity,merged[-1][1],max(end,merged[-1][2]))
                else: merged.append((identity,start,end))
            ranges=merged
        else:
            ranges.append(key)
            self.clip_anchor=None if modifier==Qt.ShiftModifier else (media.info.id,track,a)
        if hasattr(self,'_timeline_drag'): self._timeline_drag.finish()
        self.stop_track_drag(); self.anchor=None; self.gesture=None; self.selection_track=track
        self.cross_origin=None; self.cross_target=None; self.move_span=None
        self.clipsPicked.emit(tuple(ranges),media.info.id,min(b-1,max(a,int(frame))))
        self.finish_range_drag(); self.update(); e.accept()
        return True
