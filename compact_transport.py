# SPDX-License-Identifier: GPL-3.0-only
from PySide6.QtCore import QObject, QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget, QAbstractButton, QAbstractSlider, QBoxLayout, QFrame, QMenu, QScrollArea

from drag import ContinuousDrag
from studio_transport import TransportButton
from ui_text import tr


class TransportGrip(QWidget):
    HEIGHT = 5

    def __init__(self, bar):
        super().__init__(bar.strip)
        self.bar = bar
        self.origin = None
        self.setCursor(Qt.SizeVerCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(tr('Redimensionner les commandes de lecture'))
        self.setToolTip(tr('Glisser verticalement pour redimensionner · Double-clic pour rétablir la taille'))

    def set_editable(self, enabled):
        if not enabled and self.origin is not None:
            self.origin = None
            self.bar.set_size(self.original, False)
        self.setEnabled(enabled)
        self.setVisible(enabled)
        self.bar.schedule()

    def paintEvent(self, event):
        width = min(72, self.width() // 3)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#92a6b8'))
        painter.drawRoundedRect((self.width()-width)//2, 1, width, 3, 1.5, 1.5)
        painter.end()

    def contextMenuEvent(self, event):
        if not self.isEnabled(): return
        menu = QMenu(self)
        menu.addAction(tr('Rétablir la taille des commandes de lecture'), self.reset_if_editable)
        menu.exec(event.globalPos())
        menu.deleteLater()
        event.accept()

    def reset_if_editable(self):
        if self.isEnabled(): self.bar.reset_size()

    def mousePressEvent(self, event):
        if self.isEnabled() and event.button() == Qt.LeftButton:
            self.original = self.bar.preferred
            self.origin = event.globalPosition().y(), self.bar.size
            event.accept()
        else:
            super().mousePressEvent(event)

    def resize_to_pointer(self, event, save):
        y, size = self.origin
        delta = round(y - event.globalPosition().y())
        if delta or self.bar.preferred != self.original:
            self.bar.set_size(size + delta if delta else self.original, save)

    def mouseMoveEvent(self, event):
        if self.origin is not None and event.buttons() & Qt.LeftButton:
            self.resize_to_pointer(event, False)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.origin is not None:
            self.resize_to_pointer(event, True)
            self.origin = None
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.reset_if_editable()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Home):
            event.accept()
            return True
        if event.type() in (QEvent.Hide, QEvent.UngrabMouse, QEvent.WindowDeactivate) and self.origin is not None:
            self.bar.set_size(self.original, False)
            self.origin = None
        return super().event(event)

    def keyPressEvent(self, event):
        if not self.isEnabled(): return
        if event.key() == Qt.Key_Escape and self.origin is not None:
            self.bar.set_size(self.original, False)
            self.origin = None
        elif event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.bar.set_size(self.bar.size + (2 if event.key() == Qt.Key_Up else -2), True)
        elif event.key() == Qt.Key_Home:
            self.bar.reset_size()
        else:
            super().keyPressEvent(event)



class CompactTransport(QObject):
    def __init__(self, strip, left, center, right, window):
        super().__init__(strip)
        self.strip, self.left, self.center, self.right = strip, left, center, right
        self.window = window
        strip.setAttribute(Qt.WA_Hover)
        self.scrub_owner = None
        self.scrubbing = False
        self.preferred = max(24, min(72, window.settings.value('playback/controlSize', 32, type=int)))
        self.size = 32
        self.grip = TransportGrip(self)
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

    def reset_size(self):
        self.grip.origin = None
        self.set_size(32, True)

    def set_size(self, size, save):
        self.preferred = max(24, min(72, size))
        if save:
            self.window.settings.setValue('playback/controlSize', self.preferred)
        self.schedule()

    def fit_size(self, usable):
        # Keep a single row where it fits at 100%. A compact dock reserves
        # a separate row for the volume control and audio progress.
        # The eight minimum button widths total 175 at 100%. The volume
        # adds 60 scalable pixels and 70 fixed pixels for the scale and value.
        if usable >= 430:
            limit = (usable - 120) * 32 // (175 + 60)
        else:
            limit = max(32, min(42, (usable - 20) * 32 // 175, self.window.height() // 11))
            if not self.grip.isHidden() and not self.window.transport_widget.isFloating():
                # At minimum height the dock title bars share the two-row panel's space.
                limit = min(limit, 24 + max(0, self.window.height()-400)//2)
        size = min(self.preferred, limit)
        if self.size == size:
            return
        self.size = size
        factor = size / 32
        for button in self.center.findChildren(TransportButton):
            button.set_scale(factor)
        self.window.volume.set_scale(factor)
        # A/B lives in its own nested layout. Its bounds must be refreshed
        # before the outer layout decides whether both groups fit on one row.
        groups = self.center.layout()
        for i in range(groups.count()):
            child = groups.itemAt(i).widget()
            if child and child.layout():
                child.layout().invalidate()
                child.layout().activate()
                child.updateGeometry()
        groups.invalidate()
        groups.activate()
        self.right.layout().invalidate()

    def update_geometry(self):
        strip = self.strip
        width = strip.width()
        padding = 8 if width<550 else 15
        usable = max(1,width-2*padding)
        self.fit_size(usable)
        right = self.right.sizeHint()
        left = self.left.sizeHint()
        groups = self.center.layout()
        group_minimum = sum(groups.itemAt(i).minimumSize().width() for i in range(groups.count()))
        wrap = group_minimum + groups.spacing() * (groups.count()-1) > usable
        direction = QBoxLayout.TopToBottom if wrap else QBoxLayout.LeftToRight
        if groups.direction()!=direction:
            groups.setDirection(direction)
        center = self.center.sizeHint()
        single_width = usable - right.width() - left.width() - 10
        needed = self.center.minimumSizeHint().width() if usable >= 430 else center.width()
        self.compact = wrap or needed > single_width
        center_width = min(center.width(), usable if self.compact else single_width)
        content_width = max(self.center.minimumSizeHint().width(),center_width)
        clipped = content_width>usable
        stack_status = left.width() > 0 and left.width() + right.width() > usable
        side_height = left.height() + right.height() if stack_status else max(left.height(), right.height())
        row = center.height() if self.compact else max(center.height(), side_height)
        edge = 0 if self.grip.isHidden() else self.grip.HEIGHT
        height = edge + row + (side_height + 1 if self.compact else 0) + (5 if clipped else 0)
        if strip.minimumHeight()!=height:
            strip.setFixedHeight(height)
            dock=strip.parentWidget()
            if dock and dock.inherits('QDockWidget'):
                self.window.compact_playback_panels()
        target=strip.mapFromGlobal(self.window.mapToGlobal(QPoint(self.window.width()//2,0))).x()
        if self.window.transport_widget.isFloating(): target=width//2
        lo=padding if self.compact else padding+left.width()+5
        hi=width-padding-center_width-(0 if self.compact else right.width()+5)
        x=max(lo,min(hi,target-center_width//2))
        self.center.resize(content_width,row)
        self.controls.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if clipped else Qt.ScrollBarAlwaysOff)
        self.controls.setGeometry(x,edge,center_width,row+(5 if clipped else 0))
        side_top = height - side_height if self.compact else edge + (height - edge - side_height) // 2
        left_top = side_top if stack_status else side_top + (side_height - left.height()) // 2
        right_top = height - right.height() if stack_status else side_top + (side_height - right.height()) // 2
        self.left.setGeometry(padding,left_top,min(left.width(),usable),left.height())
        self.right.setGeometry(max(padding,width-padding-right.width()),right_top,min(right.width(),usable),right.height())
        self.controls.show()
        # The edge also spans the playback buttons and the volume area.
        self.grip.setGeometry(0, 0, width, self.grip.HEIGHT)
        self.grip.raise_()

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
                if child is self.grip or child is w.volume or isinstance(child, (QAbstractButton, QAbstractSlider)):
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
