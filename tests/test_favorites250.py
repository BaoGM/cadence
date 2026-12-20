# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from library_style import VIDEO_PATH_ROLE, FAVORITE_COUNT_ROLE
from model import Segment, State
from playlist_store import PlaylistStore, FAVORITES_ID
from test_drawing import application, window
from ui_text import tr


def populate(w, folder):
    paths = [str(folder / name) for name in ('Zèbre.mp4', 'A.mov', 'Son.mp3')]
    for path in paths:
        Path(path).write_bytes(b'original')
    w.doc.media = {k: dict(id=k, name=Path(p).name, path=p, proxy=str(folder / (k+'.cache')),
                           has_video=k!='s', frames=40, fps=24, width=1280, height=720)
                   for k, p in zip('abs',paths)}
    w.doc.state = State(tuple(Segment(k, 0, 40) for k in 'aba'), position=22)
    w.reference_order = ['a','b']
    w.library_signature = None
    w.refresh_library()
    w.refresh_reference_queue()
    w.library.show()
    panel = w.playlists_panel
    key = panel.store.create('Vidéos favorites', paths[:2])
    panel.rebuild((key, None))
    return panel, key, paths


def star(view, row):
    rect = view.visualItemRect(view.item(row))
    return QPoint(rect.right()-12, rect.center().y())


def test_star_across_views_and_occurrences(window, tmp_path, application):
    w = window
    panel, key, paths = populate(w, tmp_path)
    original = w.doc.signature()
    views = w.playlist, w.media_list, panel.files, w.reference_list
    assert w.playlist.item(2).data(VIDEO_PATH_ROLE) == paths[0]
    for tab, view in enumerate(views):
        w.library_tabs.setCurrentIndex(tab)
        application.processEvents()
        view.setCurrentRow(1)
        opened = []
        view.itemDoubleClicked.connect(lambda *_: opened.append(True))
        assert view.item(0).data(VIDEO_PATH_ROLE) == paths[0]
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, star(view,0))
        assert panel.is_favorite(paths[0]) == (tab % 2 == 0)
        assert not panel.is_favorite(paths[1])
        assert panel.store.files(FAVORITES_ID) == ([paths[0]] if tab % 2 == 0 else [])
        assert view.currentRow() == 1 and not opened
        assert w.doc.signature() == original and w.doc.state.position == 22
        assert w.reference_order == ['a','b'] and panel.current == (key, None)
    assert panel.store.files(key) == paths[:2]
    assert all(Path(path).read_bytes() == b'original' for path in paths)


def test_persistence_order_and_remove_only_favorite(window, tmp_path, application):
    w = window
    panel, key, paths = populate(w, tmp_path)
    panel.set_favorites([paths[0], paths[1], paths[0]], True)
    panel.set_favorites([paths[0]], True)
    saved = PlaylistStore(panel.store.path)
    assert saved.files(FAVORITES_ID) == paths[:2]
    panel.store = saved
    panel.rebuild((FAVORITES_ID,None))
    w.library_tabs.setCurrentWidget(panel)
    application.processEvents()
    assert panel.tree.currentItem() is panel.favorites_node
    assert panel.favorites_node.data(0, FAVORITE_COUNT_ROLE) == 2
    panel.apply_sort('name')
    assert panel.all_paths() == paths[1::-1]
    panel.remove_selected_entries()
    assert panel.store.files(FAVORITES_ID) == paths[:2]
    QTest.mouseClick(panel.files.viewport(),Qt.LeftButton,Qt.NoModifier,star(panel.files,0))
    assert panel.all_paths() == [paths[0]]
    assert panel.favorites_node.data(0, FAVORITE_COUNT_ROLE) == 1
    panel.files.setCurrentRow(0)
    panel.remove_files()
    assert panel.all_paths() == [] and not panel.favorite_keys
    assert not panel.open_button.isEnabled()
    disk = PlaylistStore(saved.path)
    assert disk.files(FAVORITES_ID) == [] and disk.files(key) == paths[:2]
    assert all(Path(path).read_bytes() == b'original' for path in paths)


def test_menu_toggles_selected_videos_only(window, application, tmp_path, monkeypatch):
    w = window
    panel, key, paths = populate(w, tmp_path)
    actions = []
    def choose(menu, pos):
        labels = {a.text():a for a in menu.actions()}
        label = tr('Retirer des favoris' if panel.favorite_keys else 'Ajouter aux favoris')
        assert label in labels
        actions.append(label)
        labels[label].trigger()
    class InspectMenu(QMenu):
        exec = choose
    for module in ('app','playlist_ui','reference_panel'):
        monkeypatch.setattr(module+'.QMenu', InspectMenu)
    for i, view in enumerate((w.playlist, w.media_list, panel.files, w.reference_list)):
        w.library_tabs.setCurrentIndex(i)
        application.processEvents()
        view.selectAll()
        point = view.visualItemRect(view.item(0)).center()
        if i < 2:
            w.library_context(view, point)
        elif i == 2:
            panel.files_menu(point)
        else:
            w.reference_context(point)
        assert panel.store.files(FAVORITES_ID) == (paths[:2] if i%2==0 else [])
        assert len(actions) == i+1
    assert panel.store.files(key) == paths[:2]
    assert not panel.is_favorite(paths[2])
    w.playlist.setCurrentRow(0)
    panel.set_favorites([paths[0]],True)
    w.playlist.selectAll()
    menu = QMenu()
    panel.favorite_menu(menu, w.playlist)
    assert {a.text() for a in menu.actions()} == {tr('Ajouter aux favoris'),tr('Retirer des favoris')}


def test_star_cancel_and_failed_save(window, application, tmp_path, monkeypatch):
    panel, key, paths = populate(window, tmp_path)
    view = panel.files
    window.library_tabs.setCurrentWidget(panel)
    application.processEvents()
    point = star(view, 0)
    QTest.mousePress(view.viewport(),Qt.LeftButton,Qt.NoModifier,point)
    QTest.mouseRelease(view.viewport(),Qt.LeftButton,Qt.NoModifier,point-QPoint(40,0))
    assert not panel.favorite_keys
    def fail(*args):
        raise OSError('write error')
    errors = []
    monkeypatch.setattr(panel.store,'commit',fail)
    monkeypatch.setattr(window,'error',errors.append)
    QTest.mouseClick(view.viewport(),Qt.LeftButton,Qt.NoModifier,point)
    assert errors == ['write error']
    assert not panel.favorite_keys and panel.favorites_node is None
    assert not PlaylistStore(panel.store.path).favorites()


def test_favorites_survive_missing_media_and_keep_dates(tmp_path):
    store = PlaylistStore(tmp_path/'lists.json')
    a, b = [str(tmp_path / name) for name in ('même.mp4','autre.mov')]
    assert store.set_favorites([a,b,a],True)
    store.opened(FAVORITES_ID,None,[b])
    dates = store.favorites()['file_dates'][1]
    assert dates[1]
    store.set_favorites([a],False)
    assert store.favorites()['file_dates'] == [dates]
    assert store.files(FAVORITES_ID) == [b]
    assert not Path(b).exists()
