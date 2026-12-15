# SPDX-License-Identifier: GPL-3.0-only
from PySide6.QtCore import Qt
from test_drawing import application, window
from test_references1100 import media
from model import State, Segment
from preferences import ShortcutDialog, save_preferences, saved_update_settings
import admin_mode


def test_update_options_locked_and_preserved(window, monkeypatch):
    monkeypatch.setattr(admin_mode, 'allowed', lambda: False)
    assert saved_update_settings() == dict(auto_update_check=True, update_previews=True)
    dialog = ShortcutDialog(window.action_registry, window.preferences, window)
    for box in (dialog.auto_update_check, dialog.update_previews):
        assert not box.isEnabled() and box.isChecked()
    monkeypatch.setattr(admin_mode, 'allowed', lambda: True)
    save_preferences(dict(window.preferences, update_previews=False))
    monkeypatch.setattr(admin_mode, 'allowed', lambda: False)
    save_preferences(dict(window.preferences, auto_update_check=False, update_previews=True))
    assert saved_update_settings() == dict(auto_update_check=True, update_previews=False)
    dialog.reject()


def test_restore_size_or_interface(window):
    bar = window.compact_transport
    dialog = ShortcutDialog(window.action_registry, window.preferences, window)
    for reset in (dialog.reset_controls.click, dialog.restore_interface):
        bar.set_size(58, True)
        reset()
        assert bar.preferred == 32
        assert window.settings.value('playback/controlSize', 32, type=int) == 32
    dialog.reject()


def listings(w):
    w.request_frame = lambda *args, **kwargs: None
    w.doc.media = {key: media(key) for key in 'zab'}
    w.doc.state = State(tuple(Segment(key, 0, 24) for key in 'zab'))
    w.refresh_library()
    w.reference_order = list('zaba')
    w.rebuild_reference_index()


def ids(widget):
    return [widget.item(i).data(Qt.UserRole) for i in range(widget.count())]


def test_media_and_reference_display_order(window):
    w = window
    listings(w)
    refs, clips = w.reference_list, w.media_list
    w.reference_sort.set_order('manual')
    w.media_sort.set_order('manual')
    initial = w.doc.signature()
    refs.item(1).setSelected(True)
    refs.item(2).setSelected(True)
    w.media_sort.set_order('name')
    w.reference_sort.set_order('name', True)
    assert ids(clips) == list('abz')
    assert ids(refs) == [0,2,1,3]
    assert sorted(i.data(Qt.UserRole) for i in refs.selectedItems()) == [1,2]
    assert not refs.dragEnabled() and not refs.acceptDrops()
    assert w.doc.signature() == initial and w.reference_order == list('zaba')
    positions = []
    w.seek = positions.append
    w.seek_reference(refs.item(3))
    w.seek_media(clips.item(1))
    assert positions == [71,48]
    w.media_sort.set_order('opened', True)
    w.reference_sort.set_order('opened', True)
    assert ids(clips) == list('bza') and ids(refs) == [1,3,0,2]
    assert w.settings.value('library/references/sort') == 'opened'
    w.library_signature = None
    w.media_sort.dates.clear()
    w.refresh_library()
    assert ids(clips) == list('bza')
    w.reference_sort.set_order('manual')
    assert ids(refs) == [0,1,2,3] and refs.dragEnabled() and refs.acceptDrops()
    assert ids(clips) == list('bza')
    w.media_sort.set_order('manual')
    assert ids(clips) == list('zab')
    w.reference_sort.set_order('name')
    refs.clearSelection()
    refs.item(1).setSelected(True)
    assert refs.item(1).data(Qt.UserRole) == 3
    removed = []
    w.set_reference_sequence = lambda entries: removed.extend(m['id'] for m in entries)
    w.remove_reference_items()
    assert removed == list('zab')


def test_added_dates_and_legacy_sources(window, monkeypatch):
    w = window
    monkeypatch.setattr('source_order.timestamp', lambda: 2000)
    w.doc.drawing_transfer_id = 'new_document'
    w.doc.project_path = 'existing.cadence'
    w.reference_sources = {key: media(key) for key in 'abc'}
    w.reference_order = ['a']
    w.rebuild_reference_index()
    w.reference_order.append('b')
    w.rebuild_reference_index()
    monkeypatch.setattr('source_order.timestamp', lambda: 3000)
    w.reference_order.append('c')
    w.rebuild_reference_index()
    w.reference_sort.set_order('added', True)
    assert ids(w.reference_list) == [2,1,0]
    w.reference_sort.dates.clear()
    w.reference_sort.document = None
    w.rebuild_reference_index()
    w.reference_sort.set_order('added')
    assert ids(w.reference_list) == [1,2,0]
    w.reference_sort.set_order('manual')


def test_sort_language_live(window):
    import ui_text
    from live_language import retranslate
    initial = ui_text.language()
    panel = window.playlists_panel
    buttons = (panel.tree_sort_button, panel.file_sort_button, window.media_sort.button, window.reference_sort.button)
    try:
        for lang, prefix in [('en','Sort '),('fr','Trier ')]:
            retranslate(window, lang)
            for button in buttons:
                assert button.accessibleName().startswith(prefix)
                assert button.toolTip().startswith(prefix)
    finally:
        retranslate(window, initial)
