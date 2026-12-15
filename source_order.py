# SPDX-License-Identifier: GPL-3.0-only
"""Display order for project sources. Comparison indices always stay in project order."""
from hashlib import sha256
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidgetItem, QPushButton

from library_style import style_button
from playlist_store import PlaylistStore, SORT_MODES, timestamp, valid_date
from playlist_ui import choose_sort_order, update_sort_button
from ui_text import tr


class SourceItem(QListWidgetItem):
    rank = 0

    def __lt__(self, other):
        return self.rank < other.rank


class SourceOrder:
    def __init__(self, window, listing, section, label, header):
        self.window = window
        self.listing = listing
        self.section = section
        self.label = label
        self.prefix = 'library/' + section
        mode = window.settings.value(self.prefix + '/sort', 'manual')
        self.mode = mode if mode in SORT_MODES else 'manual'
        self.descending = window.settings.value(self.prefix + '/descending', False, type=bool)
        self.button = style_button(QPushButton(), 'library-sort', True)
        header.addWidget(self.button)
        self.button.clicked.connect(self.choose)
        self.document = None
        self.dates = {}
        self.update_button()

    def update_button(self):
        update_sort_button(self.button, tr(self.label), self.mode, self.descending)

    def choose(self):
        order = choose_sort_order(self.button, self.mode, self.descending)
        if order:
            self.set_order(*order)

    def set_order(self, mode, descending=False):
        if mode not in SORT_MODES:
            raise ValueError(mode)
        self.mode, self.descending = mode, bool(descending) and mode != 'manual'
        self.window.settings.setValue(self.prefix + '/sort', self.mode)
        self.window.settings.setValue(self.prefix + '/descending', self.descending)
        self.update_button()
        self.apply()

    def begin_rows(self):
        doc = self.window.doc
        changed = self.document != doc.drawing_transfer_id
        if changed:
            self.document = doc.drawing_transfer_id
            self.dates.clear()
        # Opening a pre-existing project cannot establish the date it was assembled.
        self.added = 0 if changed and doc.project_path else timestamp()

    def register(self, item, source):
        item.original = self.listing.count()
        item.source_name = source['name']
        identity = os.path.normcase(source.get('path') or source['id'])
        if identity not in self.dates:
            digest = sha256((self.document + '\0' + identity).encode('utf-8','surrogatepass')).hexdigest()
            key = self.prefix + '/dates/' + digest
            saved = self.window.settings.value(key)
            try:
                added, opened = (valid_date(int(value)) for value in saved)
            except (TypeError, ValueError, OverflowError):
                added, opened = self.added, 0
                if added:
                    self.window.settings.setValue(key, [str(added), '0'])
            self.dates[identity] = dict(key=key, added=added, opened=opened)
        item.dates = self.dates[identity]
        self.listing.addItem(item)

    def opened(self, item):
        dates = item.dates
        dates['opened'] = timestamp()
        self.window.settings.setValue(dates['key'], [str(dates['added']), str(dates['opened'])])
        if self.mode == 'opened':
            self.apply()
            self.listing.scrollToItem(item)

    def apply(self):
        if self.section == 'references':
            self.listing.setDragEnabled(self.mode == 'manual')
            self.listing.setAcceptDrops(self.mode == 'manual')
            self.window.ref_button_state()
        rows = [self.listing.item(i) for i in range(self.listing.count())]
        natural = sorted(rows, key=lambda item: item.original)
        result = PlaylistStore.ordered(natural, lambda item: item.source_name,
                                       lambda item, mode: item.dates[mode], (self.mode, self.descending))
        if result == rows:
            return
        for rank, item in enumerate(result):
            item.rank = rank
        self.listing.sortItems(Qt.AscendingOrder)
        if self.listing.currentItem():
            self.listing.scrollToItem(self.listing.currentItem())
