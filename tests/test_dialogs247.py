# SPDX-License-Identifier: GPL-3.0-only
import gc
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QLineEdit, QListView, QPushButton

from test_drawing import application, window
from ui_text import tr


def test_qt_file_dialog_lifetime(window, application, tmp_path, monkeypatch):
    folder = tmp_path / 'références A & B'
    folder.mkdir()
    target = folder / 'plan.mp4'
    target.write_bytes(b'unchanged')
    monkeypatch.chdir(tmp_path)
    received, errors, observed = [], [], []
    monkeypatch.setattr(window, 'add_reference_paths', received.append)
    monkeypatch.setattr(sys, 'excepthook', lambda *args: errors.append(''.join(traceback.format_exception(*args))))
    window.show_references()
    plus = next(b for b in window.library_tabs.widget(window.reference_tab).findChildren(QPushButton)
                if b.accessibleName() == tr('Ajouter des références…'))
    manager = application.cadence_file_places
    previous = set(manager._qt_dialogs)

    def visit():
        # Qt created this modal dialog; no local reference must keep its wrapper alive.
        gc.collect()
        dialog = application.activeModalWidget()
        QTimer.singleShot(30, finish)
        dialog.setDirectory(str(folder))
        labels = dialog.findChild(QListView, 'sidebar').cadence_labels
        labels.refresh()

    def finish():
        gc.collect()
        dialog = application.activeModalWidget()
        try:
            star = dialog.cadence_favorite
            star.refresh()
            observed.append(star.isChecked())
            if len(observed) in (1, 5):
                star.click()
            if len(observed) == 1:
                dialog.findChild(QLineEdit, 'fileNameEdit').setText(target.name)
                dialog.accept()
        finally:
            if dialog.isVisible():
                dialog.reject()

    for launch in (plus.click, window.open_video,
                   lambda: QFileDialog.getSaveFileName(window, 'Save', str(tmp_path)),
                   lambda: QFileDialog.getExistingDirectory(window, 'Folder', str(tmp_path)),
                   plus.click, plus.click):
        QTimer.singleShot(30, visit)
        launch()
        application.processEvents()
        assert not errors, errors
        assert set(manager._qt_dialogs) == previous
    assert observed == [False, True, True, True, True, False]
    assert len(received) == 3 and list(map(Path, received[0])) == [target]
    assert target.read_bytes() == b'unchanged'
