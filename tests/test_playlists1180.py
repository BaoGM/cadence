# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace
from pathlib import Path
import threading

import pytest
from PySide6.QtCore import Qt, QFile, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QListView, QMenu, QMessageBox, QTreeView

from drawing import DrawingKey, Mark
from model import Segment, locate
from playlist_store import PlaylistStore, scan_folder, copy_into_folder
from test_render1170 import application, clips, document
from test_sync1120 import pump


def test_folder_scan_exclusions_refresh_order_and_persistence(tmp_path):
    folder = tmp_path / 'médias'; folder.mkdir()
    child = folder / 'séquence'; child.mkdir()
    for name in ('a.mp4', 'b.MOV', 'readme.txt'): (folder / name).write_bytes(b'data')
    (child / 'c.mp4').write_bytes(b'data')
    store = PlaylistStore(tmp_path / 'lists.json')
    identity = store.create('Travail', root=folder)
    directories, files = scan_folder(folder)
    assert directories == [str(child)] and len(files) == 2
    store.scanned(identity, folder, files)
    store.set_files(identity, list(reversed(files)), folder)
    store.scanned(identity, folder, files)
    assert store.files(identity, folder) == list(reversed(files))
    store.set_files(identity, [files[1]], folder, [files[0]])
    assert Path(files[0]).exists()
    store.scanned(identity, folder, files)
    assert store.files(identity, folder) == [files[1]]
    (folder / 'd.webm').write_bytes(b'new')
    directories, files = scan_folder(folder)
    store.scanned(identity, folder, files, refresh=True)
    assert len(store.files(identity, folder)) == 3
    reopened = PlaylistStore(store.path)
    assert reopened.entries == store.entries
    reopened.rename(identity, 'Travail renommé'); reopened.remove(identity)
    assert not reopened.entries and all(Path(p).exists() for p in files)


def test_copy_keeps_original_and_collision_and_cancel_rolls_back(tmp_path):
    from media import Cancelled
    source = tmp_path / 'test.mp4'; source.write_bytes(b'a' * 5000000)
    folder = tmp_path / 'destination'; folder.mkdir(); (folder / source.name).write_bytes(b'keep')
    paths = copy_into_folder([source], folder, lambda *args: None, threading.Event())
    assert Path(paths[0]).name == 'test (2).mp4' and Path(paths[0]).read_bytes() == source.read_bytes()
    assert (folder / source.name).read_bytes() == b'keep'
    cancel = threading.Event()
    with pytest.raises(Cancelled):
        copy_into_folder([source, source], folder, lambda *args: cancel.set(), cancel)
    assert sorted(p.name for p in folder.iterdir()) == ['test (2).mp4', 'test.mp4']
    assert source.exists()


def test_failed_save_preserves_library(tmp_path, monkeypatch):
    store = PlaylistStore(tmp_path / 'lists.json'); identity = store.create('Original')
    def denied(*args): raise PermissionError('read only')
    monkeypatch.setattr(Path, 'replace', denied)
    with pytest.raises(PermissionError): store.rename(identity, 'Changed')
    assert store.entry(identity)['name'] == 'Original'
    assert PlaylistStore(store.path).entry(identity)['name'] == 'Original'


def test_open_list_archives_complete_montage_and_restores(application, clips, tmp_path, monkeypatch):
    from app import MainWindow
    monkeypatch.setenv('CADENCE_PREFS', str(tmp_path / 'prefs.json'))
    monkeypatch.setenv('CADENCE_CACHE', str(tmp_path / 'cache'))
    window = MainWindow(); panel = window.playlists_panel
    errors = []; window.error = errors.append
    old = document(clips)
    key = DrawingKey(0, 20, (Mark('brush', ((.2, .3, 1.),)),))
    old.state = replace(old.state, drawings=(key,), frame_markers=(10,))
    old.enable_track_audio(old.state.track_info.id, False)
    window.install_doc(old)
    state = old.state; undo = list(old.undo_stack)
    identity = panel.store.create('Review', [clips[1]['path'], clips[0]['path']])
    panel.rebuild((identity, None))
    try:
        panel.open_current()
        pump(application, lambda: window.job is None, timeout=30)
        assert not errors
        assert len(panel.temporary) == 1 and panel.temporary[0]['doc'] is old
        assert window.doc.state.second_track is None
        assert window.doc.state.length == 96
        assert window.doc.media[locate(window.doc.state.segments, 0)[0]]['path'] == clips[1]['path']
        assert window.doc.media[locate(window.doc.state.segments, 48)[0]]['path'] == clips[0]['path']
        panel.current = ('temporary', panel.temporary[0]['id']); panel.show_files()
        listed=panel.all_paths()
        panel.files.setCurrentRow(0); panel.remove_files()
        assert panel.all_paths()==listed[1:] and all(Path(p).is_file() for p in listed)
        panel.open_current()
        assert window.doc is old and old.state == state and old.undo_stack == undo
        assert len(panel.temporary) == 1
        panel.current = (identity, None); panel.store.set_files(identity, [tmp_path / 'missing.mp4'])
        panel.open_current()
        assert window.doc is old and errors and not window.job
    finally:
        panel.temporary.clear(); window.doc.saved_signature = window.doc.signature(); window.close()
        application.processEvents()


def test_library_removal_is_reference_only(application, tmp_path, monkeypatch):
    from app import MainWindow
    from ui_text import tr
    monkeypatch.setenv('CADENCE_PREFS', str(tmp_path / 'prefs.json'))
    root = tmp_path / 'watched'; root.mkdir()
    nested = root / 'archive'; nested.mkdir()
    paths = [root / 'a.mp4', root / 'b.mov', nested / 'notes.txt', nested / 'c.mp4']
    for path in paths: path.write_bytes(path.name.encode())
    def snapshot():
        return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in root.rglob('*')}
    original = snapshot()
    monkeypatch.setattr(QFile, 'moveToTrash', lambda *a: pytest.fail('Filesystem deletion requested'))
    window = MainWindow(); panel = window.playlists_panel
    other = panel.store.create('Other', paths[:2])
    watched = panel.store.create('Watched', root=root)
    window.show(); window.library.show(); window.library_tabs.setCurrentWidget(panel)
    panel.rebuild((watched, str(root)))
    def choose_remove(menu, point):
        actions = [a for a in menu.actions() if not a.isSeparator()]
        if menu.parent() is panel and actions[0].text() == tr('Retirer de la liste'):
            allowed = ['Retirer de la liste', 'Ajouter aux favoris', 'Retirer des favoris', 'Remplacer le chemin…', 'Afficher dans l’explorateur']
        else:
            allowed = ['Ouvrir', 'Renommer la liste…', 'Retirer de la bibliothèque', 'Actualiser']
        assert {a.text() for a in actions} <= {tr(s) for s in allowed}
        next(a for a in actions if a.text() in (tr('Retirer de la liste'),tr('Retirer de la bibliothèque'))).trigger()
    class RemovalMenu(QMenu):
        exec = choose_remove
    monkeypatch.setattr('playlist_ui.QMenu', RemovalMenu)
    try:
        pump(application, lambda: not panel.scans)
        assert not hasattr(panel, 'trash_files')
        assert panel.files.count() == 2
        node = panel.tree.currentItem()
        assert not panel.tree.mimeData([node]).hasUrls()
        assert not panel.files.mimeData([panel.files.item(0)]).hasUrls()
        panel.files.selectAll()
        panel.browse(refresh=True)
        panel.files_menu(panel.files.visualItemRect(panel.files.item(0)).center())
        pump(application, lambda: not panel.scans)
        assert not panel.all_paths()
        assert not PlaylistStore(panel.store.path).files(watched, root)
        assert panel.store.files(other) == list(map(str, paths[:2]))
        panel.browse(refresh=True); pump(application, lambda: not panel.scans)
        assert panel.files.count() == 2
        panel.files.setCurrentRow(0); panel.remove_button.click()
        assert panel.all_paths() == [str(paths[1])]
        panel.files_menu(panel.files.visualItemRect(panel.files.item(0)).center())
        assert not panel.all_paths()
        panel.tree_menu(panel.tree.visualItemRect(node).center())
        assert [e['id'] for e in PlaylistStore(panel.store.path).entries] == [other]
        assert root.is_dir() and snapshot() == original
    finally:
        window.close(); application.processEvents()


def test_library_pickers_are_read_only(application, tmp_path, monkeypatch):
    from playlist_ui import library_paths
    media = tmp_path / 'original.mov'; media.write_bytes(b'keep')
    child = tmp_path / 'important'; child.mkdir()
    notes = child / 'notes.txt'; notes.write_bytes(b'important')
    prompts = []
    def dismiss_prompt():
        box = application.activeModalWidget()
        if isinstance(box, QMessageBox):
            prompts.append(box.windowTitle())
            box.reject()
    def inspect(dialog):
        assert dialog.testOption(QFileDialog.Option.ReadOnly)
        assert dialog.testOption(QFileDialog.Option.DontUseNativeDialog)
        folder_mode = dialog.fileMode() == QFileDialog.FileMode.Directory
        assert dialog.testOption(QFileDialog.Option.ShowDirsOnly) == folder_mode
        dialog.setDirectory(str(tmp_path))
        dialog.show(); application.processEvents()
        target = child if folder_mode else media
        timer = QTimer(dialog)
        timer.timeout.connect(dismiss_prompt); timer.start(10)
        for layout, view_type, name in ((QFileDialog.List, QListView, 'listView'), (QFileDialog.Detail, QTreeView, 'treeView')):
            dialog.setViewMode(layout)
            view = dialog.findChild(view_type, name)
            assert view.model().isReadOnly() and not view.dragEnabled() and not view.acceptDrops()
            assert view.contextMenuPolicy() == Qt.PreventContextMenu
            model = view.model()
            pump(application, lambda: model.index(str(target)).isValid())
            view.setCurrentIndex(model.index(str(target))); view.setFocus()
            assert Path(model.filePath(view.currentIndex())) == target
            for modifier in (Qt.NoModifier, Qt.ShiftModifier):
                QTest.keyClick(view, Qt.Key_Delete, modifier)
            assert not prompts and target.exists()
        timer.stop()
        dialog.accept()
        return dialog.result()
    class Picker(QFileDialog):
        exec = inspect
    monkeypatch.setattr('playlist_ui.QFileDialog', Picker)
    for mode in (QFileDialog.Directory, QFileDialog.ExistingFile, QFileDialog.ExistingFiles):
        assert list(map(Path, library_paths(None, 'Library', mode))) == [child if mode == QFileDialog.Directory else media]
    assert notes.read_bytes() == b'important' and media.read_bytes() == b'keep'


def test_delete_in_library_preserves_timeline(application, clips, tmp_path, monkeypatch):
    from app import MainWindow
    monkeypatch.setenv('CADENCE_PREFS', str(tmp_path / 'prefs.json'))
    window = MainWindow(); window.show(); panel = window.playlists_panel
    window.install_doc(document(clips)); before = window.doc.state
    identity = panel.store.create('Delete test', [clips[0]['path']]); panel.rebuild((identity, None))
    window.library.show(); window.library_tabs.setCurrentWidget(panel)
    try:
        panel.files.setFocus(); panel.files.item(0).setSelected(True); application.processEvents()
        QTest.keyClick(panel.files, Qt.Key.Key_Delete)
        assert not panel.store.files(identity) and window.doc.state == before
        assert Path(clips[0]['path']).exists()
    finally:
        window.doc.saved_signature = window.doc.signature(); window.close(); application.processEvents()


def test_delete_nested_folders_and_entries_preserves_disk_and_refresh_restores(application,tmp_path,monkeypatch):
    from app import MainWindow
    from playlist_store import folder_tree_files
    monkeypatch.setenv('CADENCE_PREFS',str(tmp_path/'prefs.json'))
    root=tmp_path/'watched'; folders=[root/name for name in ('A','B','C')]
    for folder in folders:
        folder.mkdir(parents=True); (folder/'clip.mp4').touch()
    window=MainWindow(); panel=window.playlists_panel; window.show()
    window.library.show(); window.library_tabs.setCurrentWidget(panel); window.activateWindow()
    try:
        watched=panel.store.create('Shots',root=root)
        saved=panel.store.create('Saved list')
        panel.rebuild((watched,str(root)))
        tree=panel.tree; parent=tree.currentItem(); parent.setExpanded(True)
        pump(application,lambda:not panel.scans)
        tree.setCurrentItem(parent.child(0)); parent.child(1).setSelected(True)
        tree.setFocus(); application.processEvents()
        panel.browse(refresh=True,item=parent)
        QTest.keyClick(tree,Qt.Key_Delete)
        pump(application,lambda:not panel.scans)
        assert [parent.child(i).text(0) for i in range(parent.childCount())]==['C']
        persisted=PlaylistStore(panel.store.path)
        assert folder_tree_files(root,persisted.entry(watched)['folders'],threading.Event())==[str(folders[2]/'clip.mp4')]
        assert all((folder/'clip.mp4').exists() for folder in folders)
        tree.setCurrentItem(parent); pump(application,lambda:not panel.scans)
        panel.browse(refresh=True); pump(application,lambda:not panel.scans)
        assert parent.childCount()==3
        panel.rebuild((saved,None)); tree.setFocus(); QTest.keyClick(tree,Qt.Key_Delete)
        assert [entry['id'] for entry in panel.store.entries]==[watched]
    finally:
        window.close(); application.processEvents()
