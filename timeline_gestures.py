# SPDX-License-Identifier: GPL-3.0-only
from bisect import bisect_left

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QFrame
from shiboken6 import isValid

from drag import ContinuousDrag
from timeline_skin import marker_at, marker_grip_at, marker_label


class BandScrub(QObject):
    def __init__(self, timeline, band):
        super().__init__(band)
        self.timeline = timeline
        self.band = band
        self.pressed = None
        for widget in (band, *band.findChildren(QFrame)):
            widget.setMouseTracking(True)
            widget.installEventFilter(self)

    def eventFilter(self, widget, event):
        kind = event.type()
        if kind not in (QEvent.Leave,QEvent.Hide,QEvent.WindowDeactivate,QEvent.MouseButtonPress,QEvent.MouseMove,QEvent.MouseButtonRelease):
            return False
        t = getattr(self,'timeline',None)
        if t is None or not isValid(t):
            return False
        if kind == QEvent.Leave and self.pressed is None:
            t.hover_x = None
            t.update()
            return False
        if kind in (QEvent.Hide, QEvent.WindowDeactivate) and self.pressed is widget:
            self.pressed = None
            t.finish_range_drag()
            return False
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease) or not t.state or not t.state.length:
            return False
        x = t.mapFromGlobal(event.globalPosition()).x()
        frame = t.frame_for(x)
        if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            if event.modifiers() & ~Qt.ShiftModifier:
                return False
            self.pressed = widget
            t.setFocus(Qt.MouseFocusReason)
            t.begin_range_drag(frame)
        elif self.pressed is not widget:
            if kind == QEvent.MouseMove:
                t.hover_x = x
                t.update()
            return False
        if kind == QEvent.MouseButtonRelease or kind == QEvent.MouseMove and not event.buttons() & Qt.LeftButton:
            if kind == QEvent.MouseButtonRelease and event.button() != Qt.LeftButton:
                return False
            self.pressed = None
            t.finish_range_drag()
        else:
            t.update_range_drag(frame, event.modifiers())
        t.hover_x = x
        t.update()
        event.accept()
        return True


class MarkerDrag(QObject):
    def __init__(self, timeline):
        super().__init__(timeline)
        self.timeline = timeline
        self.source = None
        self.destination = None
        timeline.installEventFilter(self)

    def eventFilter(self, widget, event):
        t = self.timeline
        kind = event.type()
        if self.source is None:
            if kind != QEvent.MouseButtonPress or event.button() != Qt.LeftButton or event.modifiers() not in (Qt.NoModifier,Qt.ControlModifier):
                return False
            grip = marker_grip_at(t,event.position()) if event.modifiers()==Qt.ControlModifier else None
            if grip:
                self.source,self.original_end,self.part,_,_ = grip
                self.name = marker_label(t,None,self.source)
            else:
                hit = marker_at(t,event.position(),include_range=event.modifiers()==Qt.ControlModifier)
                if not hit:
                    return False
                self.source,self.name = hit
                notes = t.state.marker_notes
                i = bisect_left(notes,(self.source,))
                duration = notes[i][1] if i<len(notes) and notes[i][0]==self.source else 1
                self.original_end = self.source+duration
                self.part = 'body' if event.modifiers()==Qt.ControlModifier else 'seek'
            t.setFocus(Qt.MouseFocusReason)
            t.marker_hover.cancel()
            self.points,self.notes = t.state.frame_markers,t.state.marker_notes
            self.drag = ContinuousDrag(event.globalPosition())
            self.scale = t.span() / t.track_width()
            self.moved = False
            if self.part=='seek':
                t.begin_range_drag(self.source)
        elif kind == QEvent.MouseMove or kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            if self.part == 'seek' and (kind == QEvent.MouseButtonRelease or not event.buttons() & Qt.LeftButton):
                source, moved = self.source, self.moved
                self.finish()
                if not moved:
                    t.seek.emit(source)
                event.accept()
                return True
            dx = self.drag.move(event.globalPosition()).x()
            if not t.state or self.points is not t.state.frame_markers or self.notes is not t.state.marker_notes:
                self.finish()
                return True
            if abs(dx) >= 3:
                self.moved = True
            if self.moved:
                delta=round(dx*self.scale)
                if self.part=='seek':
                    frame=max(0,min(t.state.length-1,self.source+delta))
                    t.ensure_visible(frame)
                    if frame!=t.range_frame: t.update_range_drag(frame,event.modifiers())
                else:
                    if self.part=='left':
                        self.destination=max(0,min(self.original_end-1,self.source+delta))
                        self.end=self.original_end
                    elif self.part=='right':
                        self.destination=self.source
                        self.end=max(self.source+1,min(t.state.length,self.original_end+delta))
                    else:
                        duration=self.original_end-self.source
                        self.destination=max(0,min(t.state.length-duration,self.source+delta))
                        self.end=self.destination+duration
                    t.ensure_visible(self.end-1 if self.part=='right' else self.destination)
                    cursor=Qt.ClosedHandCursor if self.part=='body' else Qt.SizeHorCursor
                    t.setCursor(cursor if self.valid() else Qt.ForbiddenCursor)
            if kind == QEvent.MouseButtonRelease:
                source,target,part,moved,valid = self.source,self.destination,self.part,self.moved,self.valid()
                self.finish()
                if not moved:
                    t.seek.emit(source)
                elif valid and part=='body' and target != source:
                    t.markerMoved.emit(source, target)
                elif valid and part in ('left','right') and (target,self.end)!=(source,self.original_end):
                    t.markerResized.emit(source,target,self.end)
        elif kind == QEvent.ShortcutOverride and event.key() == Qt.Key_Escape:
            event.accept()
            return True
        elif kind == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.finish()
        elif kind == QEvent.KeyRelease and event.key()==Qt.Key_Control and not event.isAutoRepeat() and self.part!='seek':
            self.finish()
        elif kind in (QEvent.WindowDeactivate, QEvent.Hide, QEvent.FocusOut):
            self.finish()
            return False
        else:
            return False
        t.update()
        event.accept()
        return True

    def valid(self):
        if self.destination is None or self.destination == self.source:
            return True
        index = bisect_left(self.points, self.destination)
        return index == len(self.points) or self.points[index] != self.destination

    def finish(self):
        self.drag.finish()
        if self.part=='seek':
            self.timeline.finish_range_drag()
        self.source = self.destination = self.points = None
        self.timeline.unsetCursor()
        self.timeline.update()
