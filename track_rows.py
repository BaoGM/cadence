# SPDX-License-Identifier: GPL-3.0-only
from PySide6.QtCore import QEasingCurve, Qt, QTimer, QVariantAnimation
from PySide6.QtWidgets import QMenu, QScrollBar
from model import MAX_MEDIA_TRACKS, MediaTrack, TrackInfo
from ui_text import tr


class TrackScrollBar(QScrollBar):
    def __init__(self, timeline):
        super().__init__(Qt.Vertical, timeline)
        self.setObjectName('mediaTrackScroll')
        self.setFocusPolicy(Qt.NoFocus)
        self.setContextMenuPolicy(Qt.PreventContextMenu)
        self.setFixedWidth(12)
        self.setPageStep(2)
        self.setRange(0, 0)
        self.setToolTip(tr('Faire défiler les pistes avec la molette ou la barre verticale.'))
        self.setAccessibleName(tr('Défilement des pistes'))
        self.setStyleSheet('''
            QScrollBar:vertical {background:#151d27; border:0; margin:2px 2px;}
            QScrollBar::handle:vertical {background:#648093; min-height:16px; border-radius:4px;}
            QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed {background:#68e0cf;}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}
        ''')
        self.remainder = 0.
        self.hide()

    def wheelEvent(self, event):
        # One notch advances one track, independently of the system line count.
        pixels = event.pixelDelta().y()
        delta = pixels / max(1, self.height() / self.pageStep()) if pixels else event.angleDelta().y() / 120
        if event.phase() == Qt.ScrollBegin or self.remainder * delta < 0:
            self.remainder = 0.
        self.remainder += delta
        steps = int(self.remainder)
        self.remainder -= steps
        self.setValue(self.value() - steps)
        event.accept()


class ReorderPreview(QVariantAnimation):
    """Keep paint geometry separate from the stationary drop targets."""
    def __init__(self, timeline):
        super().__init__(timeline)
        self.setDuration(165)
        self.setEasingCurve(QEasingCurve.OutCubic)
        self.setStartValue(0.)
        self.setEndValue(1.)
        self.valueChanged.connect(self.advance)
        self.destination = None

    def layout(self, tracks):
        t = self.parent()
        start = t.track_scroll.value()
        end = start + t.track_scroll.pageStep()
        heights = [t.row_height(track) - t._row_padding.get(track.info.id, 0) for track in tracks]
        # A new pair can have two expanded audio lanes. Share the difference
        # within the current viewport without resizing the dock during a drag.
        extra = t.height() - t.media_top() - sum(heights[start:end])
        heights[start] += extra // 2
        heights[start+1] += extra - extra // 2
        top = t.media_top() - sum(heights[:start])
        result = {}
        for track, height in zip(tracks, heights):
            result[track.info.id] = (top, height)
            top += height
        return result

    def move_to(self, source, target):
        tracks = list(self.parent().state.tracks)
        if self.destination is None:
            self.positions = self.layout(tracks)
        tracks.insert(target, tracks.pop(source))
        destination = self.layout(tracks)
        if destination == self.destination:
            return
        self.stop()
        self.origin = self.positions
        self.destination = destination
        if self.origin != destination:
            self.start()

    def advance(self, progress):
        self.positions = {
            key: tuple(round(a + (b-a)*progress) for a,b in zip(self.origin[key], end))
            for key, end in self.destination.items()
        }
        t = self.parent()
        t.update(0, t.media_top(), t.width(), t.height()-t.media_top())

    def rows(self):
        t = self.parent()
        source = t.media_title_drag[0]
        # Paint the lifted row last so that clips never bleed through it.
        for track in sorted(t.state.tracks, key=lambda row: row.info.id == source):
            top, height = self.positions[track.info.id]
            if top < t.height() and top + height > t.media_top():
                yield track, top + 3, height

    def clear(self):
        self.stop()
        self.destination = None


class TrackRows:
    reorder_preview = None
    marker_lane_height=22
    drawing_lane_height=marker_lane_height
    audio_height=22
    collapsed_video_height=46
    expanded_video_height=57

    def ruler_y(self):
        return 0 if self.simple else self.marker_lane_height+self.drawing_lane_height

    def ruler_height(self):
        return 23 if self.simple else self.marker_lane_height

    def media_top(self):
        return self.ruler_y()+self.ruler_height()

    @property
    def active_media(self):
        if self.state is None: return MediaTrack(TrackInfo())
        return next((t for t in self.state.tracks if t.info.id==getattr(self,'active_media_id',None)),self.state.tracks[0])

    def sync_media_rows(self):
        bar = self.track_scroll
        tracks = self.state.tracks if self.state else ()
        ids = tuple(track.info.id for track in tracks)
        if getattr(self, 'media_title_drag', None) and (self.simple or ids != self._drag_order):
            self.stop_track_drag()
        active = getattr(self, 'active_media_id', None)
        bar.setMaximum(max(0, len(tracks) - bar.pageStep()))
        bar.setVisible(not self.simple and bar.maximum() > 0)
        # Keep the user's scroll position across playback and ordinary refreshes.
        key = (ids, active, self.simple)
        if key != getattr(self, '_media_focus', None):
            self._media_focus = key
            bar.remainder = 0.
            if active in ids:
                index = ids.index(active)
                bar.setValue(max(index - bar.pageStep() + 1, min(index, bar.value())))
        self.layout_media_rows()

    def layout_media_rows(self):
        if self.simple:
            self.setFixedHeight(42)
            return
        # Reserve the tallest visible pair so scrolling never moves the ruler.
        bar = self.track_scroll
        self._row_padding = {}
        host = self.window()
        height = host.height() if host is not self else 900
        short = height <= 440
        self.collapsed_video_height = 32 if short else 34 if height <= 620 else 46
        self.expanded_video_height = 44 if short else 45 if height <= 620 else 57
        self.audio_height = 22
        if height < 536 and self.state and len(self.state.tracks) > 1:
            # Below the dock layout's minimum, share the available height with the waveform.
            growth = max(0, height - 470) // 2
            self.audio_height = min(22, 12 + growth // 2)
            self.expanded_video_height = self.collapsed_video_height + growth - self.audio_height
        if bar.maximum():
            tracks = self.state.tracks
            heights = [self.row_height(t) for t in tracks]
            pairs = [a + b for a,b in zip(heights, heights[1:])]
            extra = max(pairs) - pairs[bar.value()]
            for i, padding in enumerate((extra // 2, extra - extra // 2)):
                self._row_padding[tracks[bar.value() + i].info.id] = padding
        self.setFixedHeight(self.media_height())
        self.position_track_scroll()
        if self.reorder_preview and self.reorder_preview.destination:
            self.preview_track_drag()
        self.update()

    def position_track_scroll(self):
        bar = self.track_scroll
        bar.setGeometry(self.track_header_width()-bar.width(), self.media_top(),
                        bar.width(), max(0, self.height()-self.media_top()))

    def media_header_right(self):
        return self.track_header_width() - (0 if self.track_scroll.isHidden() else self.track_scroll.width())

    def next_media_track(self, identity):
        tracks = self.state.tracks
        index = next(i for i,t in enumerate(tracks) if t.info.id == identity)
        return tracks[(index + 1) % len(tracks)]

    def media_rows(self):
        y=self.media_top()+3
        start = self.track_scroll.value()
        for track in self.state.tracks[start:start+self.track_scroll.pageStep()] if self.state else ():
            height=self.row_height(track)
            yield track,y,height
            y+=height

    def row_height(self, track):
        return self.video_height(track) + (self.audio_height if track.info.audio_expanded else 0)

    def video_height(self,track):
        base = self.expanded_video_height if track.info.audio_expanded else self.collapsed_video_height
        return base + self._row_padding.get(track.info.id, 0)

    def media_row_at(self,y):
        return next((track for track,top,height in self.media_rows() if top-3<=y<top+height-3),None)

    def media_track_y(self,kind):
        if self.simple:
            if kind=='drawing': return 17
            row=self.simple_track_rect()
            return int(row.bottom() if kind=='audio' else row.top())
        top=next((y for track,y,height in self.media_rows() if track.info.id==self.active_media.info.id),self.media_top()+3)
        return self.marker_lane_height+self.drawing_lane_height//2 if kind=='drawing' else top+self.video_height(self.active_media) if kind=='audio' else top

    def media_height(self):
        return max((y+height-3 for track,y,height in self.media_rows()),default=116)

    def activate_media_row(self,y):
        if self.simple: return
        track=self.media_row_at(y)
        if track is not None and track.info.id!=getattr(self,'active_media_id',None):
            self.active_media_id=track.info.id
            self.mediaTrackSelected.emit(track.info.id,'activate')

    def can_add_at_cursor(self,marker):
        if not self.state or not self.state.length: return False
        if marker and self.state.selection: return True
        frame=self.state.position
        if not 0<=frame<self.state.length: return False
        if marker:
            from bisect import bisect_left
            points=self.state.frame_markers
            i=bisect_left(points,frame)
            return i==len(points) or points[i]!=frame
        from drawing import active_key
        return active_key(self.state.drawings,frame) is None

    def press_media_title(self,event):
        if event.button()!=Qt.LeftButton: return False
        x,y=event.position().x(),event.position().y()
        if x>=self.track_left():
            if self.simple or event.modifiers()!=Qt.AltModifier or not self.state or len(self.state.tracks)<2:
                return False
            row = self.media_row_at(y)
            if row is None:
                return False
            # Keep Alt-drag on clips and selected ranges available for clip transfers.
            from model import locate
            frame = int(self.raw_frame(x))
            if self.state.selected_range_at(frame,row.info.id):
                return False
            if any(locate(parts,frame)[0] is not None for parts in (row.segments,row.audio)):
                return False
        if self.simple:
            if self.state and y>=self.media_top() and event.modifiers()==Qt.ControlModifier:
                self.mediaTrackSelected.emit(self.active_media.info.id,'toggle')
            elif self.state and len(self.state.tracks)>1 and y>=self.media_top() and event.modifiers()==Qt.NoModifier:
                other=self.next_media_track(self.active_media.info.id)
                self.active_media_id=other.info.id
                self.mediaTrackSelected.emit(other.info.id,'replace')
                self.update()
            event.accept()
            return True
        if y<self.ruler_y() and x>=self.track_left()-30 and self.state and self.state.length:
            marker=y<self.marker_lane_height
            if self.can_add_at_cursor(marker):
                if marker: self.markerAdded.emit(self.state.position)
                else: self.drawingKeyAdded.emit()
            event.accept()
            return True
        track=self.media_row_at(y)
        if track is None: return False
        if x>=self.media_header_right()-30 and event.modifiers()==Qt.NoModifier:
            self.mediaAudioEnabled.emit(track.info.id,not track.info.audio_enabled)
        elif x<23 and event.modifiers()==Qt.NoModifier:
            self.mediaAudioExpanded.emit(track.info.id,not track.info.audio_expanded)
        else:
            self.active_media_id=track.info.id
            self.mediaTrackSelected.emit(track.info.id,'toggle' if event.modifiers()&Qt.KeyboardModifier.ControlModifier else 'replace')
            self.media_title_drag=(track.info.id,y,event.modifiers()==Qt.AltModifier)
            self._drag_order=tuple(t.info.id for t in self.state.tracks)
            self.reorder_line=None
            if self.media_title_drag[2]:
                self.setFocus(Qt.MouseFocusReason)
                self.setCursor(Qt.ClosedHandCursor)
        event.accept()
        return True

    def toggle_media_selection(self,event):
        if event.button()!=Qt.LeftButton or event.modifiers()!=Qt.ControlModifier: return False
        if self.simple:
            track=self.active_media if self.state and self.simple_track_rect().contains(event.position()) else None
        else: track=self.media_row_at(event.position().y())
        if track is None: return False
        self.mediaTrackSelected.emit(track.info.id,'toggle')
        event.accept(); return True

    def begin_cross_drag(self,event):
        self.cross_origin=None; self.cross_target=None; self.cross_copy=False
        if self.state.second_track is None or not event.modifiers() & Qt.AltModifier: return
        if self.simple and not self.simple_track_rect().contains(event.position()): return
        target=self.context_target(event.position().x(),event.position().y(),False)
        if target is None: return
        a,b,kind=target
        from model import locate
        if all(locate(segments,a)[0] is None for segments in (self.active_media.segments,self.active_media.audio)): return
        self.cross_origin=(self.active_media.info.id,a,b)

    def update_cross_drag(self,event,x):
        origin=getattr(self,'cross_origin',None)
        if origin is None or self.gesture not in ('move','copy','transfer'): return False
        if not event.modifiers() & Qt.AltModifier:
            self.clear_clip_drag()
            return True
        pos=event.position()
        if self.simple:
            in_title=(0<=pos.x()<self.track_left() and self.simple_track_rect().top()<=pos.y()<self.height())
            target=self.next_media_track(origin[0]) if in_title else None
        else:
            target=self.media_row_at(pos.y()) if self.rect().contains(pos.toPoint()) else None
        if target is None or target.info.id==origin[0]:
            self.cross_target=None
            if self.gesture=='transfer': self.update(); return True
            return False
        self.cross_target=target.info.id
        if self.gesture!='transfer':
            self.cross_copy=self.gesture=='copy'
            self.cross_origin=(origin[0],self.move_span[0],self.move_span[1])
            self.gesture='transfer'; self.finish_range_drag()
        if self.simple: x=self.x_for(origin[1])+self.grab_offset
        frame=max(0,min(self.state.length,round(self.raw_frame(x-self.grab_offset)))); at=0
        for segment in target.segments:
            end=at+segment.length
            if at<frame<end and segment.media is not None:
                frame=at if frame-at<=end-frame else end; break
            at=end
        self.snap_drop(frame,x); return True

    def stop_track_drag(self):
        self.media_title_drag=None
        self.reorder_line=None
        if self.reorder_preview:
            self.reorder_preview.clear()
        if hasattr(self,'reorder_timer'):
            self.reorder_timer.stop()
        self.unsetCursor()
        self.update()

    def move_track_drag(self,event):
        if not event.buttons() & Qt.LeftButton:
            self.stop_track_drag()
            return
        self.reorder_position=event.position()
        if not hasattr(self,'reorder_timer'):
            self.reorder_timer=QTimer(self)
            self.reorder_timer.setInterval(420)
            self.reorder_timer.timeout.connect(self.scroll_dragged_track)
        self.preview_track_drag()
        event.accept()

    def preview_track_drag(self):
        source,start,_=self.media_title_drag
        point=self.reorder_position
        y=point.y()
        target=self.media_row_at(y) if self.rect().contains(point.toPoint()) else None
        self.reorder_line=None
        direction=0
        returning = target and target.info.id == source and self.reorder_preview and self.reorder_preview.destination
        if target and (abs(y-start)>=5 or returning) and len(self.state.tracks)>1:
            order=[t.info.id for t in self.state.tracks]
            if source not in order:
                self.stop_track_drag()
                return
            if self.reorder_preview is None:
                self.reorder_preview=ReorderPreview(self)
            self.reorder_preview.move_to(order.index(source),order.index(target.info.id))
            if target.info.id!=source:
                below=order.index(target.info.id)>order.index(source)
                top,height=next((top-3,h) for t,top,h in self.media_rows() if t.info.id==target.info.id)
                self.reorder_line=top+height-2 if below else top
            if abs(y-start)>=5:
                if y<self.media_top()+9 and self.track_scroll.value()>0: direction=-1
                if y>=self.height()-9 and self.track_scroll.value()<self.track_scroll.maximum(): direction=1
        elif self.reorder_preview:
            self.reorder_preview.clear()
        self.reorder_direction=direction
        if not direction: self.reorder_timer.stop()
        elif not self.reorder_timer.isActive(): self.reorder_timer.start()
        self.setCursor(Qt.ClosedHandCursor if target else Qt.ForbiddenCursor)
        self.update()

    def scroll_dragged_track(self):
        if not getattr(self,'media_title_drag',None) or self.simple:
            self.stop_track_drag()
            return
        self.track_scroll.setValue(self.track_scroll.value()+self.reorder_direction)
        self.preview_track_drag()

    def release_media_title(self,event):
        drag=getattr(self,'media_title_drag',None)
        if drag is None: return False
        if event.button()!=Qt.LeftButton: return True
        self.stop_track_drag()
        target=self.media_row_at(event.position().y()) if self.rect().contains(event.position().toPoint()) else None
        if target and target.info.id!=drag[0] and abs(event.position().y()-drag[1])>=5:
            order = [t.info.id for t in self.state.tracks]
            if drag[0] in order:
                self.mediaTrackReordered.emit(drag[0], order.index(target.info.id) - order.index(drag[0]))
        event.accept()
        return True

    def media_header_menu(self,pos):
        if self.simple or pos.x()>=self.track_left(): return None
        track=self.media_row_at(pos.y())
        if track is None: return None
        self.active_media_id=track.info.id
        self.mediaTrackSelected.emit(track.info.id,'activate')
        menu=QMenu(self)
        self.add_media_audio_action(menu,track)
        menu.addAction(tr('Utiliser comme référence B'),lambda:self.mediaReferenceRequested.emit(track.info.id))
        menu.addAction(tr('Replier l’audio' if track.info.audio_expanded else 'Déployer l’audio'),
                       lambda:self.mediaAudioExpanded.emit(track.info.id,not track.info.audio_expanded))
        menu.addSeparator()
        for direction,title in ((-1,'Monter la piste'),(1,'Descendre la piste')):
            action=menu.addAction(tr(title),lambda checked=False,d=direction:self.mediaTrackReordered.emit(track.info.id,d))
            index=next(i for i,t in enumerate(self.state.tracks) if t.info.id==track.info.id)
            action.setEnabled(0<=index+direction<len(self.state.tracks))
        menu.addSeparator()
        action=menu.addAction(tr('Ajouter une piste média'),self.mediaTrackAdded.emit)
        action.setEnabled(len(self.state.tracks) < MAX_MEDIA_TRACKS)
        menu.addAction(tr('Supprimer la piste média'),lambda:self.mediaTrackRemoved.emit(track.info.id))
        return menu

    def add_media_audio_action(self,menu,track):
        action=menu.addAction(tr('Désactiver l’audio de la piste' if track.info.audio_enabled else 'Activer l’audio de la piste'))
        action.setData('track_audio')
        action.triggered.connect(lambda:self.mediaAudioEnabled.emit(track.info.id,not track.info.audio_enabled))
