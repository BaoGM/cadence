# SPDX-License-Identifier: GPL-3.0-only
from PySide6.QtCore import QStandardPaths, QUrl, Qt
from PySide6.QtWidgets import QFileDialog, QListView

from file_dialogs import sidebar_places, install_file_places
from test_drawing import application
from ui_text import tr


def legacy_places(root):
    paths = ['o23/loaded', 'i23/freeze-en-1797000000000000', 'p12/loaded',
             'p23/loaded', 'i18/freeze-en-1234567', 'portable/freeze-fr-1234567',
             'i12/freeze-en-1234567']
    return [QUrl.fromLocalFile(str(root/'Cadence'/'work'/'release232'/'qa'/p/'profile'/'Desktop')) for p in paths]


def test_shortcuts_preserve_personal_and_unavailable_favorites(tmp_path):
    desk = tmp_path/'Desktop'
    desk.mkdir()
    desktop = QUrl.fromLocalFile(str(desk))
    custom = QUrl.fromLocalFile(str(tmp_path/'my projects'/'Desktop'))
    offline = QUrl.fromLocalFile(str(tmp_path/'archive'/'profile'/'Desktop'))
    root = QUrl('file:')
    remote = QUrl('sftp://example.invalid/Desktop')
    old = legacy_places(tmp_path)
    before = [*old, desktop, custom, root, offline, remote, QUrl.fromLocalFile(str(desk)+'/')]
    expected = [desktop, custom, root, offline, remote]
    assert sidebar_places(before, desktop) == expected
    assert sidebar_places(expected, desktop) == expected
    assert sidebar_places(expected[1:], desktop) == expected
    assert sidebar_places(expected[1:], old[0]) == expected[1:]
    assert sidebar_places(expected[1:], QUrl()) == expected[1:]
    assert desk.is_dir()


def test_repeated_project_dialog(application, tmp_path, monkeypatch):
    monkeypatch.setenv('CADENCE_PREFS', str(tmp_path/'prefs.json'))
    install_file_places()
    desktop = QUrl.fromLocalFile(QStandardPaths.writableLocation(QStandardPaths.DesktopLocation))
    assert desktop.toLocalFile()
    dialog = QFileDialog(None, tr('Ouvrir un projet'), str(tmp_path))
    original = dialog.sidebarUrls()
    try:
        dialog.setSidebarUrls(legacy_places(tmp_path) + [desktop, QUrl.fromLocalFile(str(tmp_path))])
        assert len(dialog.sidebarUrls()) == 9
        for _ in range(3):
            dialog.show()
            application.processEvents()
            assert dialog.sidebarUrls() == [desktop, QUrl.fromLocalFile(str(tmp_path))]
            model = dialog.findChild(QListView, 'sidebar').model()
            assert model.rowCount() == 2
            assert model.index(0, 0).data(Qt.DisplayRole) == tr('Bureau')
            dialog.hide()
    finally:
        dialog.setSidebarUrls(original)
        dialog.reject()
        dialog.deleteLater()
        application.processEvents()


def test_favorites_shared_across_open_save_and_readonly(application, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from shiboken6 import delete
    from file_dialogs import location_key
    monkeypatch.setenv('CADENCE_PREFS', str(tmp_path/'prefs.json'))
    install_file_places()
    folder = tmp_path / 'Dessin & vidéo'
    folder.mkdir()
    media = folder / 'plan.txt'
    media.write_text('intact')
    key = location_key(QUrl.fromLocalFile(str(folder)))
    for i in range(4):
        dialog = QFileDialog(None, 'Test', str(folder))
        dialog.setAcceptMode(QFileDialog.AcceptSave if i == 1 else QFileDialog.AcceptOpen)
        if i == 2:
            dialog.setOption(QFileDialog.ReadOnly)
            dialog.setFileMode(QFileDialog.Directory)
        dialog.show()
        QTest.qWait(40)
        star = dialog.cadence_favorite
        assert star.isEnabled() and star.isChecked() == (i in (1,2))
        if i in (0,2):
            QTest.mouseClick(star, Qt.LeftButton)
            assert star.isChecked() == (i==0)
        assert sum(location_key(u)==key for u in dialog.sidebarUrls()) == int(i<2)
        if i==1:
            dialog.setDirectory(str(tmp_path))
            QTest.qWait(40)
            assert not star.isChecked()
            side = dialog.findChild(QListView, 'sidebar')
            row = next(j for j,u in enumerate(dialog.sidebarUrls()) if location_key(u)==key)
            item = side.model().index(row,0)
            side.scrollTo(item)
            QTest.mouseClick(side.viewport(), Qt.LeftButton, Qt.NoModifier, side.visualRect(item).center())
            QTest.qWait(40)
            assert star.isChecked() and location_key(dialog.directoryUrl()) == key
        dialog.reject()
        assert not any(location_key(u)==key for u in dialog.sidebarUrls())
        delete(dialog)
    assert media.read_text()=='intact'
