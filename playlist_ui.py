# SPDX-License-Identifier: GPL-3.0-only
from datetime import datetime
import json
import os
from fractions import Fraction
from threading import Thread
from library_style import (icon, style_button, panel_strip, panel_heading, LibrarySplitter, LibraryTree,
                           TreeRows, SourceRows, SYMBOL_ROLE, EmptyHint, set_preview, VIDEO_PATH_ROLE,
                           FAVORITE_COUNT_ROLE, FavoriteStars)
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer, QSignalBlocker, QEvent, QMimeData, QItemSelectionModel
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from shiboken6 import isValid
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget, QTreeWidgetItem,
                              QListWidget, QListWidgetItem, QAbstractItemView, QPushButton,
                              QMenu, QFileDialog, QInputDialog, QSplitter,
                              QScrollArea, QLayout, QLabel, QFrame)

from playlist_store import PlaylistStore, scan_folder, has_subfolders, copy_into_folder, canonical, path_key, VIDEO_EXTENSIONS, FAVORITES_ID
from ui_text import language, tr

LIBRARY_MIME='application/x-cadence-library'


def library_paths(parent, title, mode):
    dialog = QFileDialog(parent, title)
    try:
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
        dialog.setOption(QFileDialog.Option.ReadOnly)
        dialog.setFileMode(mode)
        dialog.setViewMode(QFileDialog.ViewMode.List)
        if mode == QFileDialog.FileMode.Directory:
            dialog.setOption(QFileDialog.Option.ShowDirsOnly)
        else:
            dialog.setOption(QFileDialog.Option.HideNameFilterDetails)
            dialog.setNameFilter(tr('Vidéos (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mpg *.mpeg *.mts *.m2ts *.wmv *.gif)'))
        # A read-only model can still start a filesystem drag to an external target.
        for view in dialog.findChildren(QAbstractItemView):
            view.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        return dialog.selectedFiles() if dialog.exec() else []
    finally:
        dialog.deleteLater()


def sort_labels():
    if language() == 'en':
        return ('Sort library', {'manual':'Manual order', 'name':'Alphabetical',
                                 'added':'Date added', 'opened':'Last opened'}, ('Ascending', 'Descending'))
    return ('Trier la bibliothèque', {'manual':'Ordre manuel', 'name':'Ordre alphabétique',
                                      'added':'Date d’ajout', 'opened':'Dernière ouverture'}, ('Croissant', 'Décroissant'))

def update_sort_button(button, title, mode, descending):
    _, labels, directions = sort_labels()
    details = labels[mode]
    if mode != 'manual':
        details += ' · ' + directions[descending]
    button.setAccessibleName(title)
    button.setToolTip(title + '\n' + details)
    button.setIcon(icon('library-sort', mode != 'manual'))


def choose_sort_order(button, mode, descending):
    menu = QMenu(button)
    _, labels, directions = sort_labels()
    choices = {}
    for key, label in labels.items():
        action = menu.addAction(label)
        action.setCheckable(True)
        action.setChecked(key == mode)
        choices[action] = key, descending if key == mode else key in ('added','opened')
    menu.addSeparator()
    for reverse, label in enumerate(directions):
        action = menu.addAction(label)
        action.setCheckable(True)
        action.setEnabled(mode != 'manual')
        action.setChecked(mode != 'manual' and reverse == descending)
        choices[action] = mode, bool(reverse)
    chosen = menu.exec(button.mapToGlobal(button.rect().bottomLeft()))
    menu.deleteLater()
    return choices.get(chosen)


class PlaylistNode(QTreeWidgetItem):
    rank = 0

    def __lt__(self, other):
        return self.rank < other.rank


class PlaylistTree(LibraryTree):
    def mimeTypes(self):
        return [LIBRARY_MIME]

    def mimeData(self,items):
        nodes=[item.data(0,Qt.UserRole) for item in items if item.data(0,Qt.UserRole)]
        data=QMimeData()
        if nodes: data.setData(LIBRARY_MIME,json.dumps(dict(node=nodes[0])).encode())
        return data


class PlaylistFiles(QListWidget):
    playRequested = Signal(list)

    def __init__(self):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.pressed_selection=None

    def mousePressEvent(self,event):
        self.pressed_selection=None
        item=self.itemAt(event.position().toPoint())
        if (item and item.isSelected() and event.button()==Qt.LeftButton and event.modifiers()==Qt.NoModifier
                and len(self.selectedIndexes())>1):
            self.pressed_selection=item,self.selectionModel().selection()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        group=self.pressed_selection
        self.pressed_selection=None
        if item and item.isSelected() and len(self.selectedIndexes())>1:
            group=item,self.selectionModel().selection()
        super().mouseDoubleClickEvent(event)
        if item and event.button() == Qt.MouseButton.LeftButton and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            if group and group[0] is item:
                self.selectionModel().select(group[1],QItemSelectionModel.ClearAndSelect)
                paths=[selected.data(Qt.UserRole) for selected in sorted(self.selectedItems(),key=self.row)]
            else: paths=[item.data(Qt.UserRole)]
            self.playRequested.emit(paths)

    def startDrag(self, actions):
        super().startDrag(actions | Qt.CopyAction)

    def mimeData(self,items):
        data=super().mimeData(items)
        paths=[item.data(Qt.UserRole) for item in sorted(items,key=self.row)]
        data.setData(LIBRARY_MIME,json.dumps(dict(paths=paths)).encode())
        return data

class PlaylistPanel(QWidget):
    scanFinished = Signal(object, object, str)

    def __init__(self, window):
        super().__init__(window)
        self.w = window; self.temporary = []; self.serial = 0; self.current = None; self.rebuilding = False
        self.scans = {}; self.pending_open = None
        self.scanFinished.connect(self.folder_scanned)
        self.pending_playback = None
        self.play_timer = QTimer(self); self.play_timer.setInterval(20)
        self.play_timer.timeout.connect(self.start_file_playback)
        self.store = None
        self.favorite_views = ()
        try: self.store = PlaylistStore()
        except (OSError, ValueError) as error:
            QTimer.singleShot(0, lambda text=str(error): window.error(text))
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget(); content.setObjectName('studioPage'); scroll.setWidget(content); outer.addWidget(scroll)
        layout = QVBoxLayout(content); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        row = panel_strip(layout)
        row.setContentsMargins(6, 6, 6, 6)
        row.setSpacing(4)
        new = QPushButton(tr('Nouveau…')); new.clicked.connect(self.create_menu); row.addWidget(new)
        self.new_button = new
        new.setAccessibleName(tr('Nouveau…'))
        new.setToolTip(tr('Nouveau…'))
        self.open_button = QPushButton(tr('Ouvrir')); self.open_button.clicked.connect(self.open_current); row.addWidget(self.open_button)
        row.addStretch()
        self.tree_sort_button = style_button(QPushButton(), 'library-sort', True)
        self.tree_sort_button.setEnabled(self.store is not None)
        self.tree_sort_button.clicked.connect(lambda: self.choose_sort(tree=True))
        row.addWidget(self.tree_sort_button)
        self.refresh_button = QPushButton(tr('Actualiser')); self.refresh_button.clicked.connect(lambda: self.browse(refresh=True)); row.addWidget(self.refresh_button)
        style_button(new,'plus'); style_button(self.open_button,'open'); style_button(self.refresh_button,'refresh',True)
        splitter = LibrarySplitter(Qt.Orientation.Vertical); splitter.setHandleWidth(6); splitter.setChildrenCollapsible(False)
        self.tree = PlaylistTree(); self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.tree.setDefaultDropAction(Qt.CopyAction)
        self.tree.setItemDelegate(TreeRows(self.tree)); self.tree.setIndentation(13); self.tree.setMouseTracking(True)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.currentItemChanged.connect(self.selected)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.itemDoubleClicked.connect(self.double_clicked)
        self.tree.itemExpanded.connect(self.expanded)
        self.tree.itemCollapsed.connect(lambda item: self.folder_icon(item,False))
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_menu)
        splitter.addWidget(self.tree)
        self.files = PlaylistFiles()
        self.files.setUniformItemSizes(True)
        self.files.setItemDelegate(SourceRows(self.files,thumbnails=window.source_previews)); self.empty_files=EmptyHint(self.files,'')
        self.files.model().rowsMoved.connect(self.reordered)
        self.files.playRequested.connect(self.open_selected_files)
        self.files.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self.files_menu)
        files_panel=QWidget(); file_layout=QVBoxLayout(files_panel)
        file_layout.setContentsMargins(0,0,0,0); file_layout.setSpacing(0)
        heading = panel_strip(file_layout, 'heading')
        heading.setContentsMargins(13, 1, 6, 1)
        self.folder_label, self.folder_count = panel_heading(heading, '')
        self.file_sort_button = style_button(QPushButton(), 'library-sort', True)
        self.file_sort_button.clicked.connect(lambda: self.choose_sort(tree=False))
        heading.addWidget(self.file_sort_button)
        file_layout.addWidget(self.files,1)
        self.clip_border = QFrame(self.files.viewport())
        self.clip_border.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.clip_border.setStyleSheet('background: transparent; border: 2px solid #72e6cf;')
        self.clip_border.hide()
        splitter.addWidget(files_panel); layout.addWidget(splitter, 1)
        splitter.setStretchFactor(0,0); splitter.setStretchFactor(1,1); splitter.setSizes([164,225])
        self.file_error = QLabel()
        self.file_error.setTextFormat(Qt.TextFormat.PlainText)
        self.file_error.setWordWrap(True)
        self.file_error.hide()
        layout.addWidget(self.file_error)
        row = panel_strip(layout,'footer'); self.file_footer=row.parentWidget()
        self.add_button = QPushButton(tr('Ajouter des vidéos…')); self.add_button.clicked.connect(self.add_files); row.addWidget(self.add_button)
        self.remove_button = QPushButton(tr('Retirer de la liste')); self.remove_button.clicked.connect(self.remove_files); row.addWidget(self.remove_button)
        row.insertStretch(1)
        style_button(self.add_button,'plus'); style_button(self.remove_button,'minus',True)
        self.remove_button.setToolTip(tr('Retirer de la liste sans effacer les fichiers du disque'))
        scroll.setMinimumWidth(204); scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.new_button_maximum = new.maximumWidth()
        self.open_button_maximum=self.open_button.maximumWidth()
        self.header_viewport=scroll.viewport()
        self.header_viewport.installEventFilter(self)
        self.update_sort_buttons()
        self.rebuild()

    def showEvent(self, event):
        super().showEvent(event)
        for view in (self.tree, self.files):
            margins = view.contentsMargins()
            row_height = max(view.itemDelegate().row_height, view.fontMetrics().height() + 8)
            view.setMinimumHeight(row_height + margins.top() + margins.bottom())

    def eventFilter(self,obj,event):
        if obj is self.header_viewport and event.type()==QEvent.Type.Resize:
            self.new_button.setText('' if obj.width() < 220 else tr('Nouveau…'))
            if obj.width() < 220:
                self.new_button.setFixedWidth(30)
            else:
                self.new_button.setMinimumWidth(0)
                self.new_button.setMaximumWidth(self.new_button_maximum)
            narrow=obj.width()<262
            self.open_button.setText('' if narrow else tr('Ouvrir'))
            if narrow: self.open_button.setFixedWidth(30)
            else:
                self.open_button.setMinimumWidth(0); self.open_button.setMaximumWidth(self.open_button_maximum)
        return super().eventFilter(obj,event)

    def update_sort_buttons(self):
        if not self.store: return
        tree = 'Sort folders and playlists' if language() == 'en' else 'Trier les dossiers et listes'
        files = 'Sort files' if language() == 'en' else 'Trier les fichiers'
        update_sort_button(self.tree_sort_button, tree, *self.store.tree_order)
        update_sort_button(self.file_sort_button, files, *self.store.file_order)

    def choose_sort(self, *, tree):
        if not self.store: return
        if tree:
            order = choose_sort_order(self.tree_sort_button, *self.store.tree_order)
        else:
            order = choose_sort_order(self.file_sort_button, *self.store.file_order)
        if order:
            self.apply_sort(*order, tree=tree)

    def apply_sort(self, mode, descending=False, *, tree=False):
        self.run(lambda: self.store.set_sort(mode, descending, tree=tree))
        self.update_sort_buttons()
        if tree:
            self.sort_tree(restore_manual=True)
            if self.tree.currentItem():
                self.tree.scrollToItem(self.tree.currentItem())
        else:
            self.refresh_order()

    def refresh_order(self):
        if not self.current or self.current[0] == 'temporary': return
        selected = set(self.selected_paths())
        self.show_files()
        if selected:
            for i in range(self.files.count()):
                row = self.files.item(i)
                if row.data(Qt.UserRole) in selected:
                    row.setSelected(True)

    def sort_tree(self, *, restore_manual=False):
        if not self.store or self.store.tree_order[0] == 'manual' and not restore_manual: return
        entries = {entry['id']: entry for entry in self.store.entries}
        def dates(item, mode):
            identity, folder = item.data(0, Qt.UserRole)
            entry = entries[identity]
            if folder and folder != entry.get('root'):
                entry = entry['folders'].get(folder, {})
            return entry.get(mode)
        # Reorder siblings in place so pending scans, selections and expanded branches survive.
        pending = [self.tree.topLevelItem(i) for i in (0, 1)]
        while pending:
            parent = pending.pop()
            rows = [parent.child(i) for i in range(parent.childCount())]
            if not rows or rows[0].data(0, Qt.UserRole) is None: continue
            pending.extend(row for row in rows if row.childCount())
            if len(rows) < 2: continue
            rows.sort(key=lambda row: row.manual_rank)
            for i, row in enumerate(self.store.ordered(rows, lambda item: item.text(0), dates, self.store.tree_order)):
                row.rank = i
            parent.sortChildren(0, Qt.AscendingOrder)

    def run(self, operation):
        try: return operation()
        except (OSError, ValueError, KeyError, StopIteration) as error: self.w.error(str(error))

    def add_node(self, parent, title, data):
        item = PlaylistNode(parent, [title]); item.setData(0, Qt.ItemDataRole.UserRole, data)
        if isinstance(parent, QTreeWidgetItem):
            parent.next_rank = getattr(parent, 'next_rank', 0) + 1
            item.manual_rank = item.rank = parent.next_rank
        if data:
            symbol='time' if data[0]=='temporary' else 'folder' if data[1] else 'list'
            item.setIcon(0,icon(symbol)); item.setData(0,SYMBOL_ROLE,symbol)
        else:
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
        return item

    def folder_icon(self,item,opened):
        data=item.data(0,Qt.ItemDataRole.UserRole)
        if data and data[0]!='temporary' and data[1]:
            symbol='opened' if opened else 'folder'
            item.setIcon(0,icon(symbol)); item.setData(0,SYMBOL_ROLE,symbol)

    def bind_favorites(self, *views):
        self.favorite_views = views
        if self.store:
            for view in views:
                view.itemDelegate().stars = FavoriteStars(view, self)

    def is_favorite(self, path):
        return path_key(path) in self.favorite_keys

    def favorite_label(self, path):
        return tr('Retirer des favoris') if self.is_favorite(path) else tr('Ajouter aux favoris')

    def favorite_menu(self, menu, view):
        if not self.store: return
        rows = sorted(view.selectedItems(), key=view.row)
        paths = [path for item in rows if (path := item.data(VIDEO_PATH_ROLE))]
        if not paths: return
        if any(not self.is_favorite(p) for p in paths):
            menu.addAction(tr('Ajouter aux favoris'), lambda: self.set_favorites(paths, True))
        if any(self.is_favorite(p) for p in paths):
            menu.addAction(tr('Retirer des favoris'), lambda: self.set_favorites(paths, False))

    def sync_favorites(self):
        entry = self.store.favorites() if self.store else None
        self.favorite_keys = {path_key(p) for p in entry['files']} if entry else set()
        if entry:
            if self.favorites_node is None:
                node = self.add_node(self.tree, tr('Vidéos favorites'), (FAVORITES_ID, None))
                node.setIcon(0, icon('favorited'))
                node.setData(0, SYMBOL_ROLE, 'favorited')
                self.favorites_node = node
            self.favorites_node.setData(0, FAVORITE_COUNT_ROLE, len(self.favorite_keys))
        for view in self.favorite_views:
            view.viewport().update()

    def set_favorites(self, paths, enabled):
        if not self.store: return
        if not self.run(lambda: self.store.set_favorites(paths, enabled)): return
        if self.current and self.current[0] == FAVORITES_ID:
            scroll = self.files.verticalScrollBar()
            position = scroll.value()
            self.refresh_order()
            scroll.setValue(position)
        else:
            self.sync_favorites()

    def rebuild(self, select=None):
        self.rebuilding = True
        current = select or self.current
        expanded={self.tree.topLevelItem(i).text(0):self.tree.topLevelItem(i).isExpanded()
                  for i in range(self.tree.topLevelItemCount())}
        with QSignalBlocker(self.tree):
            self.tree.clear()
            self.favorites_node = None
            followed = self.add_node(self.tree, tr('Dossiers suivis'), None)
            saved = self.add_node(self.tree, tr('Listes enregistrées'), None)
            temporary = self.add_node(self.tree, tr('Temporaire'), None)
            self.temporary_group = temporary
            for group,symbol in ((saved,'list'),(followed,'library'),(temporary,'time')):
                group.setIcon(0,icon(symbol)); group.setData(0,SYMBOL_ROLE,symbol)
            self.sync_favorites()
            selection = self.favorites_node if current and current[0] == FAVORITES_ID else None
            for entry in self.store.entries if self.store else []:
                if entry['id'] == FAVORITES_ID: continue
                folder = entry.get('root')
                data = (entry['id'], folder)
                item = self.add_node(followed if folder else saved, entry['name'], data)
                if folder:
                    if has_subfolders(folder,entry['folders'].get(folder,{}).get('excluded_folders',())): self.add_node(item, '…', None)
                    item.setToolTip(0, folder)
                if current and current[0] == entry['id']: selection = item
            for record in self.temporary:
                item = self.add_node(temporary, record['name'], ('temporary', record['id']))
                if current == ('temporary', record['id']): selection = item
            self.sort_tree()
            for group in (followed,saved,temporary): group.setExpanded(expanded.get(group.text(0),group is followed))
            if selection:
                if selection.parent(): selection.parent().setExpanded(True)
                self.tree.setCurrentItem(selection)
        self.rebuilding = False
        self.selected(self.tree.currentItem(), None)

    def selected(self, item, previous):
        if self.rebuilding: return
        self.current = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        self.show_files()
        if self.current and self.current[0] != 'temporary' and self.current[1]: self.browse()

    def expanded(self, item):
        self.folder_icon(item,True)
        if self.rebuilding: return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] != 'temporary' and data[1]: self.browse(item=item)

    def double_clicked(self, item, column=0):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            item.setExpanded(not item.isExpanded()); return
        if id(item) in self.scans:
            self.pending_open = data; return
        if self.w.job: return
        if data[0] != 'temporary' and data[1] and not self.store.files(*data):
            item.setExpanded(not item.isExpanded())
        else: self.open_current()

    def show_files(self):
        self.file_error.hide()
        self.rebuilding = True; self.files.clear()
        data = self.current; editable = bool(data and data[0] != 'temporary')
        if data and data[0] == FAVORITES_ID: self.sync_favorites()
        self.file_footer.setVisible(editable)
        self.refresh_button.setEnabled(editable)
        self.add_button.setEnabled(editable); self.remove_button.setEnabled(editable)
        self.file_sort_button.setVisible(editable)
        manual = editable and self.store.file_order[0] == 'manual'
        self.files.setDragDropMode(QAbstractItemView.InternalMove if manual else QAbstractItemView.DragOnly)
        self.files.setDragEnabled(bool(data)); self.files.setAcceptDrops(manual)
        paths = []
        if editable: paths = self.store.display_files(*data)
        elif data:
            record = next((r for r in self.temporary if r['id'] == data[1]), None)
            if record: paths = self.temporary_paths(record)
        for path in paths:
            source = Path(path)
            title = source.name if os.path.isfile(path) else source.name + ' — ' + tr('Introuvable')
            item = QListWidgetItem(icon('film'), title); item.setData(Qt.ItemDataRole.UserRole, path)
            video = data[0] == FAVORITES_ID or source.suffix.lower() in VIDEO_EXTENSIONS
            set_preview(item, dict(path=path, has_video=video))
            item.setToolTip(path); self.files.addItem(item)
        self.empty_files.setText(tr('Aucun fichier dans ce dossier.') if editable and data[1] else
                                 tr('Aucun fichier dans cette liste.') if data else tr('Sélectionnez un dossier ou une liste.'))
        self.empty_files.refresh()
        current=self.tree.currentItem()
        self.folder_label.setText(current.text(0) if current and data else '')
        self.folder_label.setToolTip(self.folder_label.text()); self.folder_count.setText(f"{len(paths)} {tr('fichier') if len(paths)==1 else tr('fichiers')}")
        self.folder_label.parentWidget().setVisible(bool(current and data))
        self.open_button.setEnabled(bool(paths) or bool(data and data[0] == 'temporary'))
        self.rebuilding = False

    @staticmethod
    def temporary_paths(record,*,with_keys=False):
        occurrences={}
        doc=record['doc']
        for lane,track in enumerate(doc.state.tracks):
            for segments in (track.segments,track.audio):
                frame=0
                for segment in segments:
                    if segment.media in doc.media:
                        occurrences[frame,lane,segment.media]=doc.media[segment.media]['path']
                    frame+=segment.length
        excluded=record.get('hidden_paths',())
        keys=[key for key in sorted(occurrences,key=lambda key:key[:2]) if key not in excluded]
        return keys if with_keys else [occurrences[key] for key in keys]

    def browse(self, refresh=False, item=None):
        if not self.store: return
        item = item or self.tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not data or data[0] == 'temporary': return
        identity, folder = data
        if not folder: self.show_files(); return
        token=id(item)
        if token in self.scans:
            _, previous_refresh, original_files = self.scans[token]
            self.scans[token]=(item, refresh or previous_refresh, original_files)
            return
        self.scans[token]=(item, refresh, self.store.files(identity, folder))
        records=self.store.entry(identity)['folders']
        def scan():
            try:
                dirs,files=scan_folder(folder)
                result=(dirs,files,{p for p in dirs if has_subfolders(p,records.get(p,{}).get('excluded_folders',()))})
                error=''
            except (OSError,ValueError) as exc:
                result,error=None,str(exc)
            try: self.scanFinished.emit(token,result,error)
            except RuntimeError: pass
        Thread(target=scan, name='Cadence library', daemon=True).start()

    def folder_scanned(self,token,result,error):
        item,refresh,original_files=self.scans.pop(token)
        if not isValid(item) or item.treeWidget() is not self.tree: return
        data=item.data(0,Qt.ItemDataRole.UserRole)
        identity,folder=data
        if self.store.files(identity,folder) != original_files:
            self.browse(refresh=refresh,item=item)
            return
        pending=self.pending_open==data
        if pending: self.pending_open=None
        if error:
            if self.current==data: self.file_error.setText(error); self.file_error.show()
            return
        directories,files,expandable=result
        def apply():
            self.store.scanned(identity, folder, files, refresh, directories=directories)
            hidden={path_key(p) for p in self.store.entry(identity)['folders'][canonical(folder)].get('excluded_folders',())}
            visible=[directory for directory in directories if path_key(directory) not in hidden]
            existing = {item.child(i).data(0, Qt.ItemDataRole.UserRole): item.child(i) for i in range(item.childCount())}
            for key, child in list(existing.items()):
                if key is None or key[1] not in visible: item.removeChild(child)
            for directory in visible:
                if (identity, directory) not in existing:
                    child = self.add_node(item, self.store.folder_name(identity, directory), (identity, directory))
                    child.setToolTip(0, directory)
                    if directory in expandable: self.add_node(child, '…', None)
                elif directory not in expandable:
                    child = existing[(identity, directory)]
                    while child.childCount(): child.takeChild(0)
                elif not existing[(identity, directory)].childCount():
                    self.add_node(existing[(identity, directory)], '…', None)
            self.sort_tree()
            if self.current == data: self.show_files()
        self.run(apply)
        if pending and self.current==data: self.double_clicked(item)

    def create_menu(self):
        if self.w.job or not self.store: return
        menu = QMenu(self)
        menu.addAction(tr('Liste vide…'), self.new_list)
        menu.addAction(tr('Liste depuis des fichiers…'), self.list_from_files)
        menu.addAction(tr('Suivre un dossier…'), self.follow_folder)
        menu.exec(self.mapToGlobal(self.rect().topLeft()))

    def choose_files(self):
        return library_paths(self, tr('Ajouter des vidéos'), QFileDialog.FileMode.ExistingFiles)

    def new_list(self, paths=()):
        if self.w.job or not self.store: return
        name, ok = QInputDialog.getText(self, tr('Nouvelle liste'), tr('Nom'))
        if ok and name.strip():
            identity = self.run(lambda: self.store.create(name, paths))
            if identity: self.rebuild((identity, None))

    def list_from_files(self):
        paths = self.choose_files()
        if paths: self.new_list(paths)

    def follow_folder(self):
        paths = library_paths(self, tr('Suivre un dossier'), QFileDialog.FileMode.Directory)
        if not paths: return
        folder = paths[0]
        identity = self.run(lambda: self.store.create(Path(folder).name, root=folder))
        if identity: self.rebuild((identity, folder))

    def selected_paths(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.files.selectedItems()]

    def all_paths(self):
        return [self.files.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.files.count())]

    def add_files(self):
        if not self.w.job: self.add_paths(self.choose_files())

    def accepts_timeline_clip(self, point):
        if self.w.job or not self.store or not self.current or self.current[0] == 'temporary' or self.current[1]:
            return False
        view = self.files.viewport()
        return (view.isVisible() and view.isEnabled()
                and self.window().childAt(self.window().mapFromGlobal(point)) is view)

    def show_clip_target(self, active):
        if active:
            self.clip_border.setGeometry(self.files.viewport().rect())
            self.clip_border.raise_()
        self.clip_border.setVisible(active)

    def append_timeline_spans(self, segments, spans):
        from model import slice_segments
        keys = dict.fromkeys(seg.media for start, end in spans
                             for seg in slice_segments(segments, start, end) if seg.media is not None)
        paths = (self.w.doc.media.get(key, {}).get('path') for key in keys)
        existing = {path_key(p) for p in self.all_paths()}
        additions = [p for p in paths if p and path_key(p) not in existing]
        if additions:
            self.add_paths(additions)
            self.files.scrollToBottom()

    def drop_videos(self, paths, item=None):
        destination = item.data(0, Qt.UserRole) if item else self.current
        if destination and destination[0] != 'temporary':
            if item: self.tree.setCurrentItem(item)
            self.add_paths(paths)
        else:
            self.new_list(paths)

    def add_paths(self, paths):
        if self.w.job or not self.store or not self.current or self.current[0] == 'temporary': return
        paths = [p for p in paths if Path(p).is_file() and Path(p).suffix.lower() in VIDEO_EXTENSIONS]
        if not paths: return
        identity, folder = self.current
        def success(added):
            self.run(lambda: self.store.set_files(identity, self.store.files(identity, folder) + added, folder))
            if self.current == (identity, folder): self.show_files()
        if folder:
            self.w.begin_task('Copie des vidéos', lambda p, c: copy_into_folder(paths, folder, p, c), success)
        else: success(paths)

    def reordered(self, *args):
        if self.rebuilding or not self.current or self.current[0] == 'temporary': return
        identity, folder = self.current
        if self.w.job or self.store.file_order[0] != 'manual': self.show_files(); return
        self.run(lambda: self.store.set_files(identity, self.all_paths(), folder))

    def preserve_exclusions(self, item):
        # A refresh started before a removal must not bring that item back.
        token = id(item)
        if token in self.scans:
            _, _, original_files = self.scans[token]
            self.scans[token] = (item, False, original_files)

    def remove_files(self):
        if self.w.job or not self.current: return
        removed = self.selected_paths()
        if not removed: return
        keys = {path_key(p) for p in removed}
        identity, folder = self.current
        if identity=='temporary':
            record=next((r for r in self.temporary if r['id']==folder),None)
            if record:
                row_ids=self.temporary_paths(record,with_keys=True)
                record.setdefault('hidden_paths',set()).update(row_ids[self.files.row(item)] for item in self.files.selectedItems())
                self.show_files()
            return
        def remove():
            self.store.set_files(identity, [p for p in self.store.files(identity, folder) if path_key(p) not in keys], folder, removed)
            self.preserve_exclusions(self.tree.currentItem())
        self.run(remove)
        self.show_files()

    def files_menu(self, point):
        item = self.files.itemAt(point)
        if not item or self.w.job or not self.current: return
        if not item.isSelected(): self.files.setCurrentItem(item)
        menu = QMenu(self)
        menu.aboutToHide.connect(menu.deleteLater)
        if self.current[0] != FAVORITES_ID:
            menu.addAction(tr('Retirer de la liste'), self.remove_files)
        self.favorite_menu(menu, self.files)
        if self.current[0]=='temporary':
            menu.exec(self.files.mapToGlobal(point)); return
        if len(self.files.selectedItems()) == 1: menu.addAction(tr('Remplacer le chemin…'), self.relocate_file)
        menu.addAction(tr('Afficher dans l’explorateur'), lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(item.data(Qt.ItemDataRole.UserRole)).parent))))
        menu.exec(self.files.mapToGlobal(point))

    def relocate_file(self):
        if self.w.job or not self.current or self.current[0] == 'temporary': return
        selected = self.selected_paths()
        if len(selected) != 1: return
        chosen = library_paths(self, tr('Retrouver la vidéo'), QFileDialog.FileMode.ExistingFile)
        if not chosen: return
        replacement = chosen[0]
        identity, folder = self.current; previous = selected[0]; paths = self.store.files(identity, folder)
        def success(copied):
            self.run(lambda: self.store.set_files(identity, [copied[0] if p == previous else p for p in paths], folder, [previous]))
            if self.current == (identity, folder): self.show_files()
        if folder:
            self.w.begin_task('Copie des vidéos', lambda p, c: copy_into_folder([replacement], folder, p, c), success)
        else: success([replacement])

    def tree_menu(self, point):
        item = self.tree.itemAt(point)
        if not item or self.w.job: return
        if item.isSelected() and len(self.tree.selectedItems())>1:
            menu=QMenu(self)
            menu.addAction(tr('Retirer de la bibliothèque'),self.remove_selected_entries)
            menu.exec(self.tree.mapToGlobal(point))
            return
        self.tree.setCurrentItem(item)
        data = self.current
        if not data: return
        menu = QMenu(self); menu.addAction(tr('Ouvrir'), self.open_current).setEnabled(self.open_button.isEnabled())
        if data[0] == FAVORITES_ID:
            menu.exec(self.tree.mapToGlobal(point))
            return
        menu.addAction(tr('Renommer la liste…'), self.rename)
        if data[0] != 'temporary':
            menu.addAction(tr('Retirer de la bibliothèque'), self.remove_selected_entries)
            if data[1]: menu.addAction(tr('Actualiser'), lambda: self.browse(refresh=True))
        else: menu.addAction(tr('Retirer de la bibliothèque'), self.remove_temporary)
        menu.exec(self.tree.mapToGlobal(point))

    def rename(self):
        if not self.current or self.w.job or self.current[0] == FAVORITES_ID: return
        identity, folder = self.current
        item = self.tree.currentItem()
        name, ok = QInputDialog.getText(self, tr('Renommer la liste'), tr('Nom'), text=item.text(0))
        if ok and name.strip():
            if identity == 'temporary':
                record = next((r for r in self.temporary if r['id'] == folder), None)
                if record: record['name'] = name.strip(); item.setText(0, name.strip())
            else:
                def apply():
                    self.store.rename(identity, name, folder); item.setText(0, name.strip())
                    self.folder_label.setText(item.text(0)); self.folder_label.setToolTip(item.text(0))
                    self.sort_tree()
                self.run(apply)

    def remove_temporary(self):
        if not self.current or self.current[0] != 'temporary' or self.w.job: return
        self.temporary = [r for r in self.temporary if r['id'] != self.current[1]]
        self.current = None; self.rebuild()

    def remove_selected_entries(self):
        if self.w.job: return
        items=[item for item in self.tree.selectedItems()
               if item.data(0,Qt.UserRole) and item is not self.favorites_node]
        if not items: return
        nodes=[item.data(0,Qt.UserRole) for item in items]
        saved=[node for node in nodes if node[0]!='temporary']
        def remove():
            if saved: self.store.remove_nodes(saved)
            temporary={folder for identity,folder in nodes if identity=='temporary'}
            self.temporary=[rec for rec in self.temporary if rec['id'] not in temporary]
            with QSignalBlocker(self.tree):
                for item in items:
                    if item.treeWidget() is self.tree:
                        self.preserve_exclusions(item.parent())
                        item.parent().removeChild(item)
            self.selected(self.tree.currentItem(),None)
        self.run(remove)

    def archive_current(self):
        w = self.w; doc = w.doc
        if not doc.media and not doc.state.drawings: return
        w.drawing.finish(); w.commit_exposure(); w.clip_tools.commit()
        doc.review = w.comparison_snapshot()
        self.serial += 1
        name = Path(doc.project_path).stem if doc.project_path else next((m['name'] for m in doc.media.values()), tr('Montage'))
        self.temporary.append(dict(id=self.serial, name=f'{self.serial}. {name} · {datetime.now():%H:%M:%S}', doc=doc,
                                   zoom=w.timeline.zoom, start=w.timeline.view_start))
        self.add_node(self.temporary_group, self.temporary[-1]['name'], ('temporary', self.serial))

    def play_file(self, path):
        if self.w.job: return
        self.open_paths([path], autoplay=True)

    def open_selected_files(self,paths):
        if not paths or self.w.job: return
        if len(paths)==1: self.play_file(paths[0])
        else:
            track=self.w.doc.active_track
            self.w.media_source_drops.insert_library(dict(paths=paths),track.info.id,track.length,autoplay=True)

    def show_file_error(self, message):
        self.file_error.setText(tr(message))
        self.file_error.show()

    def start_file_playback(self):
        doc = self.pending_playback
        if doc is self.w.doc and self.w.job: return
        self.play_timer.stop(); self.pending_playback = None
        if doc is self.w.doc and not self.w.transport.running:
            self.w.toggle_play()

    def open_current(self):
        if self.w.job or not self.current: return
        identity, folder = self.current; w = self.w
        if identity == 'temporary':
            record = next((r for r in self.temporary if r['id'] == folder), None)
            if not record: return
            self.archive_current(); self.temporary.remove(record)
            w.install_doc(record['doc']); w.timeline.zoom = record['zoom']; w.timeline.view_start = record['start']
            w.sync_timeline_scroll(); self.current = None; self.rebuild(); return
        paths = self.store.display_files(identity, folder)
        self.open_paths(paths)

    def record_opened(self, source, paths):
        if not source or source[0] == 'temporary': return
        self.run(lambda: self.store.opened(*source, paths))
        if self.store.tree_order[0] == 'opened':
            self.sort_tree()
            if source == self.current and self.tree.currentItem():
                self.tree.scrollToItem(self.tree.currentItem())
        if self.store.file_order[0] == 'opened' and source == self.current:
            self.refresh_order()

    def open_paths(self, paths, autoplay=False):
        w = self.w
        if w.job: return
        if not paths: return
        self.file_error.hide()
        source = self.current
        report_error = self.show_file_error if autoplay else w.error
        missing = [p for p in paths if not Path(p).is_file()]
        if missing:
            report_error(tr('Vidéos introuvables. Actualisez le dossier ou corrigez les chemins avant d’ouvrir la liste.') + '\n\n' + '\n'.join(missing)); return
        quality = w.preferences.get('preview_quality', 'native')
        def prepare(progress, cancel):
            from media import prepare_batch
            from model import Document
            items = prepare_batch(paths, None, progress, cancel, quality=quality, defer_audio=True)
            doc = Document(Fraction(items[0]['fps'])); doc.append_media(items); doc.undo_stack.clear()
            if autoplay: doc.saved_signature = doc.signature()
            return doc
        def success(doc):
            self.archive_current(); w.install_doc(doc); w.timeline.reset_view(); w.viewer.reset_view()
            self.record_opened(source, paths)
            if autoplay:
                self.pending_playback = doc; self.play_timer.start()
        title = 'Préparation du média' if len(paths)==1 else 'Ouverture de la liste'
        w.begin_media_open(paths, title, prepare, success, report_error)
