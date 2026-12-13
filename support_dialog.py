# SPDX-License-Identifier: GPL-3.0-only
"""Native bilingual Support form. No network activity occurs before explicit submission."""

import logging
from pathlib import Path
import sys
import uuid

from PySide6.QtCore import QStandardPaths, QThread, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QTabWidget, QVBoxLayout, QWidget)

import support_ticket as ticket
from diagnostics import log_directory
from ui_text import language


class Delivery(QThread):
    def __init__(self, base, report, files, online, parent):
        super().__init__(parent)
        self.base, self.report, self.files, self.online = base, report, files, online
        self.folder, self.code, self.receipt = None, 'write', ''

    def run(self):
        try:
            self.folder = ticket.save_bundle(self.base, self.report, self.files)
            if self.online:
                self.code = 'uncertain'
                self.code, self.receipt = ticket.submit(self.report)
            else:
                self.code = 'saved'
            logging.info('Support result: %s files=%d', self.code, len(self.files))
            if self.receipt:
                with (self.folder / 'GitHub.txt').open('x', encoding='utf-8') as stream:
                    stream.write(self.receipt + '\n')
        except Exception as exc:
            logging.error('Support delivery: %s, error=%s', self.code, type(exc).__name__)


class SupportDialog(QDialog):
    def __init__(self, parent, version):
        super().__init__(parent)
        self.lang = language()
        self.version = version
        self.system = ('Windows • build ' + str(sys.getwindowsversion().build)
                       if sys.platform == 'win32' else sys.platform)
        self.job = None
        self.private = False
        self.drafts, self.requests = {}, {}
        self.setWindowTitle('Cadence · Support')
        self.setMinimumSize(460, 420)
        self.resize(660, 680)
        self.setStyleSheet("""
            QPlainTextEdit, QLineEdit, QListWidget {background:#121a22; border:1px solid #40505e;
                border-radius:4px; padding:4px; color:#e7edf4;}
            QLineEdit:focus, QPlainTextEdit:focus {border:1px solid #4bcabb;}
            QScrollArea {border:0;}
            QPushButton#ticketSend {background:#2d776f; color:white; padding:6px 12px;}
            QPushButton#ticketSend:hover {background:#358c82;}
        """)
        t = self._t
        layout = QVBoxLayout(self)
        layout.setSpacing(9)
        self.kind = QComboBox()
        self.kind.addItems([ticket.label({'kind': key, 'lang': self.lang}, key) for key in ('bug', 'security')])
        self.kind.setMinimumHeight(30)
        layout.addWidget(self.kind)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        fields = QWidget()
        grid = QGridLayout(fields)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(fields)
        self.tabs.addTab(scroll, t('Signalement', 'Report'))
        self.fields, self.labels = {}, {}
        for key, row, col, span, height in (
                ('title', 0, 0, 2, 0), ('version', 2, 0, 1, 0), ('system', 2, 1, 1, 0),
                ('steps', 4, 0, 2, 86), ('expected', 6, 0, 1, 82), ('actual', 6, 1, 1, 82),
                ('contact', 8, 0, 2, 0)):
            label = self.labels[key] = QLabel()
            label.setWordWrap(True)
            grid.addWidget(label, row, col, 1, span)
            field = self.fields[key] = QPlainTextEdit() if height else QLineEdit()
            if height:
                field.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
                field.setMinimumHeight(height)
                field.setTabChangesFocus(True)
                grid.setRowStretch(row + 1, 1)
            else:
                field.setMaxLength(ticket.LIMITS[key])
                field.setMinimumHeight(29)
            label.setBuddy(field)
            grid.addWidget(field, row + 1, col, 1, span)
        self.grid = grid
        self.fields['contact'].setPlaceholderText(t('Adresse e-mail ou identifiant GitHub', 'Email address or GitHub username'))
        attachments = QWidget()
        attachments_layout = QVBoxLayout(attachments)
        files_scroll = QScrollArea()
        files_scroll.setWidgetResizable(True)
        files_scroll.setWidget(attachments)
        self.tabs.addTab(files_scroll, t('Journal et fichiers', 'Log and files'))
        attachments_layout.addWidget(QLabel(t('Texte joint au signalement GitHub', 'Text included in the GitHub report')))
        logs = QHBoxLayout()
        attachments_layout.addLayout(logs)
        self._button(logs, t('Journal récent', 'Recent log'), lambda: self._add_log(True))
        self._button(logs, t('Ajouter .log / .txt', 'Add .log / .txt'), lambda: self._add_log(False))
        log = self.fields['log'] = QPlainTextEdit()
        log.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        log.setTabChangesFocus(True)
        log.setMinimumHeight(60)
        log.setPlaceholderText(t('Facultatif · Retirez les informations confidentielles avant l’envoi.',
                                 'Optional · Remove confidential details before sending.'))
        self._button(logs, t('Effacer', 'Clear'), log.clear)
        attachments_layout.addWidget(log, 2)
        attachments_layout.addWidget(QLabel(t('Fichiers conservés uniquement dans le dossier local',
                                              'Files saved only in the local folder')))
        self.files = QListWidget()
        self.files.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.files.setMinimumHeight(38)
        attachments_layout.addWidget(self.files, 1)
        files = QHBoxLayout()
        attachments_layout.addLayout(files)
        self._button(files, t('Ajouter des fichiers…', 'Add files…'), self._add_files)
        self._button(files, t('Retirer', 'Remove'), self._remove)
        folder = QHBoxLayout()
        layout.addLayout(folder)
        folder.addWidget(QLabel(t('Dossier local', 'Local folder')))
        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        self.path = QLineEdit(str(Path(base or Path.home()) / 'Cadence' / 'Support'))
        self.path.setMinimumHeight(29)
        self.path.setToolTip(self.path.text())
        self.path.textChanged.connect(self.path.setToolTip)
        folder.addWidget(self.path, 1)
        self._button(folder, t('Parcourir…', 'Browse…'), self._browse)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet('color:#f3c77a;')
        layout.addWidget(self.notice)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self._button(actions, t('Fermer', 'Close'), self.reject)
        actions.addStretch(1)
        self._button(actions, t('Enregistrer localement', 'Save locally'), lambda: self._start(False))
        self.send = self._button(actions, '', lambda: self._start(True))
        self.send.setObjectName('ticketSend')
        self.kind.currentIndexChanged.connect(self._change)
        self._change(0, initial=True)
        self.fields['title'].setFocus()

    def _t(self, fr, en):
        return fr if self.lang == 'fr' else en

    @staticmethod
    def _button(layout, title, slot):
        button = QPushButton(title)
        button.setMinimumHeight(29)
        button.setAutoDefault(False)
        button.clicked.connect(slot)
        layout.addWidget(button)
        return button

    def _report(self):
        return dict(kind='security' if self.private else 'bug', lang=self.lang,
                    **{key: (field.text() if isinstance(field, QLineEdit) else field.toPlainText()).strip()
                       for key, field in self.fields.items()})

    def _paths(self):
        return [self.files.item(i).text() for i in range(self.files.count())]

    def _change(self, index, initial=False):
        if not initial:
            self.drafts[self.private] = (self._report(), self._paths())
        self.private = bool(index)
        state, files = self.drafts.get(self.private, ({'version': self.version, 'system': self.system}, []))
        self.files.clear()
        self.files.addItems(files)
        for key, field in self.fields.items():
            value = state.get(key, '')
            if isinstance(field, QLineEdit):
                field.setText(value)
            else:
                field.setPlainText(value)
        for key, label in self.labels.items():
            label.setText(ticket.label({'kind': 'security' if self.private else 'bug', 'lang': self.lang}, key)
                          + ('' if key == 'contact' else ' *'))
        for key, visible in [('expected', not self.private), ('contact', self.private)]:
            self.labels[key].setVisible(visible)
            self.fields[key].setVisible(visible)
        for row, widget in [(6, self.labels['actual']), (7, self.fields['actual'])]:
            self.grid.removeWidget(widget)
            self.grid.addWidget(widget, row, 0 if self.private else 1, 1, 2 if self.private else 1)
        t = self._t
        self.send.setText(t('Envoyer en privé', 'Send privately') if self.private else t('Publier sur GitHub', 'Publish on GitHub'))
        self.notice.setText(t('Le rapport et le journal seront envoyés en privé sur GitHub. N’incluez aucun secret.',
                              'The report and log will be sent privately to GitHub. Do not include secrets.')
                            if self.private else
                            t('Le rapport et le journal seront publics sur GitHub. Retirez les données personnelles ou confidentielles.',
                              'The report and log will be public on GitHub. Remove personal and confidential details.'))
        self.tabs.setCurrentIndex(0)

    def _add_log(self, recent):
        path = (log_directory() / 'cadence.log' if recent else
                QFileDialog.getOpenFileName(self, 'Support', str(log_directory()), '*.txt *.log')[0])
        if not path:
            return
        try:
            text = ticket.read_log(path, recent)
        except (ValueError, OSError):
            QMessageBox.warning(self, 'Support', self._t('Journal indisponible ou invalide (.log ou .txt, 1 Mo maximum).',
                                                        'Log unavailable or invalid (.log or .txt, max 1 MB).'))
            return
        self.fields['log'].appendPlainText(text)
        self.fields['log'].setFocus()

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, self._t('Pièces locales', 'Local attachments'))
        for path in paths:
            if path not in self._paths():
                self.files.addItem(path)
                self.files.item(self.files.count() - 1).setToolTip(path)

    def _remove(self):
        if self.files.currentRow() >= 0:
            self.files.takeItem(self.files.currentRow())

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, self._t('Dossier local', 'Local folder'), self.path.text())
        if path:
            self.path.setText(str(Path(path)))

    def reject(self):
        if self.job is None:
            super().reject()

    def _start(self, online):
        if self.job is not None:
            return
        t = self._t
        base = Path(self.path.text().strip())
        if not base.is_absolute():
            QMessageBox.warning(self, 'Support', t('Choisissez un dossier local.', 'Choose a local folder.'))
            self.path.setFocus()
            return
        report = self._report()
        if online:
            error = ticket.validate(report)
            if error:
                if error in self.fields:
                    self.tabs.setCurrentIndex(int(error == 'log'))
                    self.fields[error].setFocus()
                    message = ticket.label(report, error) + t(' · À vérifier, limite de ', ' · Check this field, limit ') + str(ticket.LIMITS[error])
                else:
                    message = t('Raccourcissez le journal ou le rapport (55 000 caractères maximum).',
                                'Shorten the log or report (55,000 characters maximum).')
                QMessageBox.warning(self, 'Support', message)
                return
            if self.files.count():
                prompt = t('Les fichiers resteront dans le dossier local. Seuls le rapport et le texte du journal seront envoyés.',
                           'Files will stay in the local folder. Only the report and log text will be sent.')
                if QMessageBox.question(self, self.send.text(), prompt + '\n\n' + self.send.text() + ' ?',
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
        request = tuple(report.items())
        report['requestId'] = self.requests.setdefault(request, str(uuid.uuid4())) if online else str(uuid.uuid4())
        self.job = Delivery(base, report, self._paths(), online, self)
        self.job.finished.connect(self._finish)
        self.setEnabled(False)
        self.setWindowTitle('Support · ' + (t('Envoi…', 'Sending…') if online else t('Enregistrement…', 'Saving…')))
        self.job.start()

    def _finish(self):
        job, self.job = self.job, None
        job.deleteLater()
        self.setEnabled(True)
        self.setWindowTitle('Cadence · Support')
        t = self._t
        if not job.folder:
            QMessageBox.warning(self, 'Support', t('Enregistrement incomplet. Vérifiez le dossier et les fichiers. Aucun envoi.',
                                                   'Save incomplete. Check the folder and files. Nothing was sent.'))
            return
        messages = {
            'saved': t('Enregistré localement.', 'Saved locally.'),
            'sent': t('Envoi confirmé sur GitHub.', 'GitHub submission confirmed.'),
            'unavailable': t('Envoi impossible. Vérifiez la connexion ou réessayez plus tard.',
                             'Could not send. Check your connection or try again later.'),
            'uncertain': t('Envoi non confirmé. Vérifiez la réception avant tout nouvel envoi.',
                           'Delivery unconfirmed. Verify receipt before resending.'),
            'rate_limited': t('Limite d’envoi atteinte. Réessayez plus tard.', 'Submission limit reached. Try again later.'),
            'invalid': t('Vérifiez les champs et la longueur du journal.', 'Check the fields and log length.'),
            'challenge': t('Vérification expirée. Réessayez.', 'Verification expired. Try again.'),
        }
        box = QMessageBox(self)
        box.setWindowTitle('Support')
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(messages[job.code] + ('\n' + job.receipt if job.receipt else ''))
        box.setInformativeText(t('Copie locale', 'Local copy') + '\n' + str(job.folder))
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.setStandardButtons(QMessageBox.Ok)
        folder = box.addButton(t('Ouvrir le dossier', 'Open folder'), QMessageBox.ActionRole)
        link = None
        if job.receipt.startswith('https://'):
            link = box.addButton(t('Voir sur GitHub', 'View on GitHub'), QMessageBox.ActionRole)
        box.exec()
        if box.clickedButton() is folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(job.folder)))
        elif link and box.clickedButton() is link:
            QDesktopServices.openUrl(QUrl(job.receipt))
        if job.code == 'sent':
            self.accept()
