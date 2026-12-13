# SPDX-License-Identifier: GPL-3.0-only
from PySide6.QtCore import QObject, QEvent, QPoint, Qt, QTimer
from PySide6.QtWidgets import QAbstractButton, QAbstractSlider, QBoxLayout, QFrame, QScrollArea

from drag import ContinuousDrag


class CompactTransport(QObject):
    def __init__(self, strip, left, center, right, window):
        super().__init__(strip)
        self.strip, self.left, self.center, self.right = strip, left, center, right
        self.window = window
        strip.setAttribute(Qt.WA_Hover)
        self.scrub_owner = None
        self.scrubbing = False
        self.parts = (left,center,right)
        for part in self.parts:
            strip.layout().removeWidget(part)
            part.installEventFilter(self)
        for column in (0,2):
            strip.layout().setColumnMinimumWidth(column,0)
        strip.layout().setContentsMargins(0,0,0,0)
        self.controls = QScrollArea(strip)
        self.controls.setFrameShape(QFrame.NoFrame)
        self.controls.setWidget(center)
        self.controls.setFocusPolicy(Qt.NoFocus)
        self.controls.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.controls.setStyleSheet('QScrollArea {background:transparent;border:0;} QScrollBar:horizontal {height:5px;}')
        self.compact = False
        self.relayout = QTimer(self)
        self.relayout.setSingleShot(True)
        self.relayout.timeout.connect(self.update_geometry)
        for part in (strip,window,self.controls.viewport()): part.installEventFilter(self)

    def schedule(self):
        if not self.relayout.isActive(): self.relayout.start(0)

    def update_geometry(self):
        strip = self.strip
        width = strip.width()
        right = self.right.sizeHint()
        left = self.left.sizeHint()
        padding = 8 if width<550 else 15
        usable = max(1,width-2*padding)
        groups = self.center.layout()
        group_minimum = sum(groups.itemAt(i).minimumSize().width() for i in range(groups.count()))
        wrap = group_minimum + groups.spacing() * (groups.count()-1) > usable
        direction = QBoxLayout.TopToBottom if wrap else QBoxLayout.LeftToRight
        if groups.direction()!=direction:
            groups.setDirection(direction)
        center = self.center.sizeHint()
        self.compact = wrap or center.width()+right.width()+left.width()+10>usable
        center_width = min(center.width(),usable)
        content_width = max(self.center.minimumSizeHint().width(),center_width)
        clipped = content_width>usable
        stack_status = left.width() > 0 and left.width() + right.width() > usable
        side_height = left.height() + right.height() if stack_status else max(left.height(), right.height())
        row = center.height() if self.compact else max(center.height(), side_height)
        height = row + (side_height + 1 if self.compact else 0) + (5 if clipped else 0)
        if strip.minimumHeight()!=height:
            strip.setFixedHeight(height)
            dock=strip.parentWidget()
            if dock and dock.inherits('QDockWidget'):
                self.window.compact_playback_panels()
        target=strip.mapFromGlobal(self.window.mapToGlobal(QPoint(self.window.width()//2,0))).x()
        if self.window.transport_widget.isFloating(): target=width//2
        lo=padding if self.compact else padding+left.width()
        hi=width-padding-center_width-(0 if self.compact else right.width())
        x=max(lo,min(hi,target-center_width//2))
        self.center.resize(content_width,row)
        self.controls.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if clipped else Qt.ScrollBarAlwaysOff)
        self.controls.setGeometry(x,0,center_width,row+(5 if clipped else 0))
        side_top = height - side_height if self.compact else (height - side_height) // 2
        left_top = side_top if stack_status else side_top + (side_height - left.height()) // 2
        right_top = height - right.height() if stack_status else side_top + (side_height - right.height()) // 2
        self.left.setGeometry(padding,left_top,min(left.width(),usable),left.height())
        self.right.setGeometry(max(padding,width-padding-right.width()),right_top,min(right.width(),usable),right.height())
        self.controls.show()

    def eventFilter(self, obj, event):
        kind = event.type()
        if hasattr(self,'relayout') and kind in (QEvent.Resize,QEvent.LayoutRequest,QEvent.Move,QEvent.Show,QEvent.Hide):
            self.schedule()
        owner = self.scrub_owner
        if owner is not None:
            if ((kind in (QEvent.Hide, QEvent.UngrabMouse) and obj in (owner, self.strip))
                    or (kind == QEvent.WindowDeactivate and obj in (owner, self.strip, self.window))):
                self.finish_scrub(False)
            elif obj is owner and (kind == QEvent.MouseMove or
                    (kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton)):
                w = self.window
                if self.scrub_doc is w.doc and not w.job:
                    divisor = w.viewer.scrub_pixels * (3 if event.modifiers() & Qt.ShiftModifier else 1)
                    frame = self.drag.scrub_frame(event.globalPosition(), self.scrub_start, divisor, w.doc.state.length)
                    target = self.scrub_start + int(frame - self.scrub_start)
                    if target != w.doc.state.position:
                        if not self.scrubbing:
                            w.begin_scrub()
                            w.timeline.set_external_scrubbing(True)
                            self.scrubbing = True
                        w.seek(target, audition=True)
                    if kind == QEvent.MouseButtonRelease:
                        self.finish_scrub(True)
                else:
                    self.finish_scrub(False)
                event.accept()
                return True
        elif (kind == QEvent.MouseButtonPress and obj is not self.window and event.button() == Qt.LeftButton
                and not event.modifiers() & ~Qt.ShiftModifier):
            w = self.window
            if w.job or not w.doc.state.length:
                return False
            child = self.strip.childAt(self.strip.mapFromGlobal(event.globalPosition()).toPoint())
            while child is not None and child is not self.strip:
                if child is w.volume or isinstance(child, (QAbstractButton, QAbstractSlider)):
                    return False
                child = child.parentWidget()
            self.scrub_owner, self.scrub_doc = obj, w.doc
            self.scrub_start = w.doc.state.position
            self.drag = ContinuousDrag(event.globalPosition())
            event.accept()
            return True
        return False

    def finish_scrub(self, restore_cursor):
        self.scrub_owner = self.scrub_doc = None
        self.drag.finish(restore=restore_cursor)
        if self.scrubbing:
            self.scrubbing = False
            self.window.timeline.set_external_scrubbing(False)
            self.window.end_scrub()
