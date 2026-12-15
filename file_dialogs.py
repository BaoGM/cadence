# SPDX-License-Identifier: GPL-3.0-only
import os
import re

from PySide6.QtCore import QObject,QEvent,QSettings,QStandardPaths,QUrl,Qt,QSize,Slot
from PySide6.QtGui import QPixmap,QIcon,QPainter,QPainterPath,QColor
from PySide6.QtWidgets import QApplication,QFileDialog,QToolButton,QListView,QFileIconProvider,QHBoxLayout,QFileSystemModel
from shiboken6 import createdByPython
from studio_icons import icon
from ui_text import tr

def navigation_icon(direction):
    icon=QIcon()
    points={'left':[(16,5),(7,12),(16,19)],'right':[(8,5),(17,12),(8,19)],'up':[(5,16),(12,7),(19,16)]}[direction]
    for scale in (1,2,3):
        for mode,color in ((QIcon.Mode.Normal,'#cbd7e4'),(QIcon.Mode.Active,'#e8edf5'),(QIcon.Mode.Disabled,'#697889')):
            pixmap=QPixmap(24*scale,24*scale); pixmap.fill(Qt.GlobalColor.transparent)
            p=QPainter(pixmap); p.scale(scale,scale); p.setRenderHint(QPainter.RenderHint.Antialiasing)
            path=QPainterPath(); path.moveTo(*points[0])
            for point in points[1:]: path.lineTo(*point)
            path.closeSubpath(); p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(color)); p.drawPath(path); p.end()
            pixmap.setDevicePixelRatio(scale); icon.addPixmap(pixmap,mode)
    return icon

class LocalizedFileIcons(QFileIconProvider):
    def type(self,info):
        if info.isDir(): return tr('Dossier')
        if info.isFile(): return tr('Fichier {extension}').format(extension=info.suffix().upper()).strip()
        return super().type(info)


class SidebarLabels(QObject):
    def __init__(self,sidebar):
        super().__init__(sidebar)
        self.model=sidebar.model()
        self.desktop=QUrl.fromLocalFile(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation))
        for signal in (self.model.dataChanged,self.model.rowsInserted,self.model.modelReset):
            signal.connect(self.refresh)
        self.refresh()

    @Slot()
    def refresh(self):
        for row in range(self.model.rowCount()):
            index=self.model.index(row,0)
            if index.data(Qt.ItemDataRole.UserRole+1)==self.desktop and index.data()!=tr('Bureau'):
                self.model.setData(index,tr('Bureau'),Qt.ItemDataRole.DisplayRole)


# Qt shares this list across applications. Old Windows QA sessions saved a
# separate Desktop under each throwaway profile, including folders now gone.
_QA_DESKTOP = re.compile(r'/cadence/work/release[0-9]+/qa/[^/]+/(?:loaded|freeze-[^/]+)/profile/desktop$', re.I)


def location_key(url):
    path = url.toLocalFile()
    return os.path.normcase(os.path.normpath(path)) if path else None


def sidebar_places(places, desktop):
    real = location_key(desktop)
    result = []
    found = False
    for url in places:
        if url.isLocalFile():
            path = url.toLocalFile()
            if _QA_DESKTOP.search(path.rstrip('/')) and not os.path.isdir(path):
                continue
            if real and location_key(url) == real:
                if not found:
                    result.append(desktop)
                    found = True
                continue
        result.append(url)
    if real and not found and os.path.isdir(desktop.toLocalFile()):
        result.insert(0, desktop)
    return result


class FavoriteButton(QToolButton):
    def __init__(self, dialog, sidebar, desktop):
        super().__init__(dialog)
        from preferences import preference_path
        self.settings = QSettings(str(preference_path().with_name('interface.ini')), QSettings.IniFormat)
        self.dialog = dialog
        self.sidebar = sidebar
        self.desktop = location_key(desktop)
        self.setObjectName('cadenceFavorite')
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setIconSize(QSize(20,20))
        self.clicked.connect(self.toggle_folder)
        dialog.finished.connect(self.release_places)
        dialog.directoryUrlEntered.connect(self.refresh)
        model = dialog.findChild(QFileSystemModel)
        if model:
            model.rootPathChanged.connect(self.refresh, Qt.QueuedConnection)
        places = sidebar.model()
        for signal in (places.rowsInserted, places.rowsRemoved, places.modelReset):
            signal.connect(self.refresh, Qt.QueuedConnection)
        self.load_places()

    def load_places(self):
        paths = self.settings.value('fileDialog/favorites', [], type=list)
        places = self.dialog.sidebarUrls()
        existing = {location_key(url) for url in places}
        self.favorites = {}
        self.shared_keys = existing
        for path in paths:
            if not isinstance(path, str) or not os.path.isabs(path):
                continue
            url = QUrl.fromLocalFile(path)
            key = location_key(url)
            if key and key != self.desktop and key not in self.favorites:
                self.favorites[key] = url
                if key not in existing:
                    places.append(url)
        if places != self.dialog.sidebarUrls():
            self.dialog.setSidebarUrls(places)
        self.refresh()

    def save_places(self):
        paths = [url.toLocalFile() for url in self.favorites.values()]
        self.settings.setValue('fileDialog/favorites', paths)
        self.settings.sync()

    @Slot()
    def release_places(self):
        # Keep Cadence's additions out of Qt's shared list. Respect removals
        # through the built-in context menu as well as the star.
        if not self.favorites:
            return
        places = self.dialog.sidebarUrls()
        local = self.favorites.keys() - self.shared_keys
        shared = [url for url in places if location_key(url) not in local]
        remaining = {location_key(url):url for url in places if location_key(url) in self.favorites}
        if remaining != self.favorites:
            self.favorites = remaining
            self.save_places()
        if shared != places:
            self.dialog.setSidebarUrls(shared)

    @Slot()
    def refresh(self):
        current = location_key(self.dialog.directoryUrl())
        saved = bool(current and any(location_key(url)==current for url in self.dialog.sidebarUrls()))
        self.setChecked(saved)
        self.setEnabled(bool(current) and current!=self.desktop)
        self.setIcon(icon('favorited', '#ffbf54') if saved else icon('favorite'))
        label = tr('Retirer ce dossier des favoris') if saved else tr('Ajouter ce dossier aux favoris')
        if current == self.desktop:
            label = tr('Bureau')
        self.setAccessibleName(label)
        self.setToolTip(label)

    @Slot()
    def toggle_folder(self):
        url = self.dialog.directoryUrl()
        current = location_key(url)
        if current and current != self.desktop:
            places = self.dialog.sidebarUrls()
            others = [place for place in places if location_key(place)!=current]
            adding = len(others)==len(places)
            self.dialog.setSidebarUrls(others+[url] if adding else others)
            if adding:
                self.favorites[current] = url
                self.sidebar.scrollToBottom()
            else:
                self.favorites.pop(current, None)
            self.save_places()
        self.refresh()


class FilePlaces(QObject):
    def __init__(self, parent):
        super().__init__(parent)
        self._qt_dialogs = {}

    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.Show and isinstance(obj,QFileDialog):
            # Static QFileDialog helpers keep only the C++ instance alive. Retain the
            # wrapper and its Python sidebar state until Qt finishes destroying it.
            key = id(obj)
            if not createdByPython(obj) and key not in self._qt_dialogs:
                self._qt_dialogs[key] = obj
                obj.destroyed.connect(lambda _obj=None, key=key: self._qt_dialogs.pop(key, None))
            filename='Nom de dossier :' if obj.fileMode()==QFileDialog.FileMode.Directory else 'Nom de fichier :'
            for role,text in ((QFileDialog.DialogLabel.LookIn,'Dossier :'),
                              (QFileDialog.DialogLabel.FileName,filename),
                              (QFileDialog.DialogLabel.FileType,'Type de fichier :')):
                obj.setLabelText(role,tr(text))
            desktop=QUrl.fromLocalFile(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation))
            places=obj.sidebarUrls()
            cleaned=sidebar_places(places,desktop)
            if cleaned!=places: obj.setSidebarUrls(cleaned)
            sidebar=obj.findChild(QListView,'sidebar')
            if sidebar:
                if not hasattr(sidebar,'cadence_labels'):
                    sidebar.cadence_labels=SidebarLabels(sidebar)
                sidebar.cadence_labels.refresh()
                # Qt can restore the width of a sidebar that only held short names.
                for row in range(sidebar.model().rowCount()):
                    item=sidebar.model().index(row,0)
                    url=item.data(Qt.ItemDataRole.UserRole+1)
                    if url==desktop or (isinstance(url,QUrl) and url.isLocalFile() and not url.toLocalFile()):
                        sidebar.setMinimumWidth(max(sidebar.minimumWidth(),sidebar.sizeHintForIndex(item).width()+12))
                if not hasattr(obj,'cadence_favorite'):
                    row=obj.findChild(QHBoxLayout,'hboxLayout')
                    if row:
                        obj.cadence_favorite=FavoriteButton(obj,sidebar,desktop)
                        row.insertWidget(1,obj.cadence_favorite)
                elif obj.cadence_favorite:
                    obj.cadence_favorite.load_places()
            if not hasattr(obj,'cadence_file_icons'):
                obj.cadence_file_icons=LocalizedFileIcons()
                obj.setIconProvider(obj.cadence_file_icons)
            if not hasattr(self,'arrows'): self.arrows={direction:navigation_icon(direction) for direction in ('left','right','up')}
            for name,direction in [('backButton','left'),('forwardButton','right'),('toParentButton','up')]:
                button=obj.findChild(QToolButton,name)
                if button: button.setIcon(self.arrows[direction]); button.setIconSize(QSize(24,24))
        return False

def install_file_places():
    app=QApplication.instance()
    if hasattr(app,'cadence_file_places'): return
    app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs,True)
    app.cadence_file_places=FilePlaces(app)
    app.installEventFilter(app.cadence_file_places)
