# SPDX-License-Identifier: GPL-3.0-only
"""Manual Flow version links. No service lookup, login or automatic navigation."""
import re

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QVBoxLayout)

from model import clip_at, valid_flow_link
from ui_text import language


TITLE = 'Flow Production Tracking'


def text(fr, en):
    return en if language() == 'en' else fr


def version_link(value):
    # A numeric project hint is redundant on a direct version link.
    url = re.sub(r'\?project_id=[0-9]{1,19}\Z', '', value.strip())
    return url if valid_flow_link(url) else ''


class FlowDialog(QDialog):
    def __init__(self, parent, link, *, opening=False):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.resize(486, 160)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        buttons = QDialogButtonBox()
        cancel = buttons.addButton(text('Annuler', 'Cancel'), QDialogButtonBox.RejectRole)
        if opening:
            layout.addWidget(QLabel(text('Ouvrir cette adresse dans le navigateur ?',
                                         'Open this address in your browser?')))
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setPlainText(link)
            view.setMinimumHeight(78)
            layout.addWidget(view)
            buttons.addButton(text('Ouvrir', 'Open'), QDialogButtonBox.AcceptRole)
            cancel.setDefault(True)
        else:
            title = QLabel(text('Lien de la version Flow (ShotGrid)', 'Flow version link (ShotGrid)'))
            self.address = QLineEdit(link)
            self.address.setPlaceholderText('https://studio.shotgrid.autodesk.com/detail/Version/123')
            title.setBuddy(self.address)
            self.address.selectAll()
            layout.addWidget(title)
            layout.addWidget(self.address)
            self.status = QLabel()
            layout.addWidget(self.status)
            self.save = buttons.addButton(text('Enregistrer', 'Save'), QDialogButtonBox.AcceptRole)
            self.address.textChanged.connect(self.validate)
            self.validate()
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def validate(self):
        value = self.address.text().strip()
        self.link = version_link(value)
        self.save.setEnabled(bool(self.link))
        if self.link and self.link != value:
            self.status.setText(text('Lien enregistré sans paramètre de navigation.',
                                     'The navigation parameter will be omitted.'))
        elif value and not self.link:
            self.status.setText(text('Lien HTTPS attendu, sans identifiants, vers /detail/Version/123.',
                                     'Use an HTTPS link to /detail/Version/123 without credentials.'))
        else:
            self.status.clear()


def open_version(parent, link):
    if not valid_flow_link(link):
        return
    url = QUrl(link, QUrl.StrictMode)
    if not url.isValid() or url.scheme() != 'https' or not url.host():
        return
    # Projects can come from other people. Show the complete destination every time.
    dialog = FlowDialog(parent, link, opening=True)
    try:
        if dialog.exec() == QDialog.Accepted and not QDesktopServices.openUrl(url):
            QMessageBox.warning(parent, TITLE, text('Impossible d’ouvrir le lien.', 'Could not open the link.'))
    finally:
        dialog.deleteLater()


def add_flow_menu(menu, timeline, identity, frame, segment):
    options = menu.addMenu(TITLE)
    options.menuAction().setData('flow')
    link = segment.flow_link

    def change(value):
        # A modal editor can outlive the clip that was under the pointer.
        track = next((t for t in timeline.state.tracks if t.info.id == identity), None)
        hit = track and clip_at(track.segments, frame)
        if hit and hit[2] is segment:
            timeline.flowLinkChanged.emit(identity, frame, value)

    def edit():
        editor = FlowDialog(timeline, link)
        try:
            if editor.exec() == QDialog.Accepted and editor.link:
                change(editor.link)
        finally:
            editor.deleteLater()

    if link:
        options.addAction(text('Ouvrir dans le navigateur…', 'Open in browser…'),
                          lambda: open_version(timeline, link)).setData('flow_open')
    label = text('Modifier le lien…', 'Edit link…') if link else text('Associer un lien…', 'Link version…')
    options.addAction(label, edit).setData('flow_edit')
    if link:
        options.addAction(text('Retirer le lien', 'Remove link'), lambda: change('')).setData('flow_remove')
