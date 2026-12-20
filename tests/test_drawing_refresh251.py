# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy

from drawing import DrawingKey, Mark
from live_language import retranslate
from model import Document, Segment, State
from review_editor import BOLD
from test_drawing import application as application, window as window
from ui_text import language


def test_drawing_rows_survive_edit_insert_remove_and_language_switch(window, application):
    w = window
    w.request_frame = lambda: None
    panel = w.drawing
    rows = panel.keys
    panel.panel.show()
    panel.drawing_sections.setCurrentIndex(1)
    dot = Mark(points=((.5, .5, 1),))
    keys = tuple(DrawingKey(i, i + 2, (dot,)) for i in (0, 3, 5, 9, 15, 23))
    w.doc.state = replace(w.doc.state, drawings=keys)
    w.refresh()
    application.processEvents()
    rows.setCurrentRow(3)
    rows.item(1).setSelected(True)
    first, last = rows.item(0), rows.item(5)
    resets = QSignalSpy(rows.model().modelReset)
    writes = QSignalSpy(rows.model().dataChanged)

    def check(selection):
        assert rows.count() == len(w.doc.state.drawings)
        for i, key in enumerate(w.doc.state.drawings):
            item = rows.item(i)
            assert item.data(Qt.UserRole) == key.start
            span = f' → {key.end-1}' if key.end > key.start + 1 else ''
            elements = 'element' if language() == 'en' else 'élément'
            if len(key.marks) != 1:
                elements += 's'
            assert item.text() == f'◆ {key.start}{span} · {len(key.marks)} {elements}'
        assert {it.data(Qt.UserRole) for it in rows.selectedItems()} == selection

    panel.commit_key(replace(keys[2], marks=(dot, dot)), 'Brush')
    check({3, 9})
    assert resets.count() == 0 and writes.count() == 1
    panel.commit_key(DrawingKey(4, 8, (dot,)), 'Split')
    check({3, 9})
    panel.commit_key(DrawingKey(8, 9, (dot,)), 'Insert')
    check({3, 9})
    assert rows.item(0) is first and rows.item(rows.count()-1) is last
    w.undo()
    check({3, 9})
    w.redo()
    check({3, 9})
    assert w.doc.delete_drawings(9, 11)
    w.refresh()
    check({3})
    w.undo()
    check({3})
    w.redo()
    check({3})
    initial = language()
    try:
        retranslate(w, 'en' if initial == 'fr' else 'fr')
        check({3})
    finally:
        retranslate(w, initial)
    check({3})
    w.install_doc(Document())
    check(set())


def test_comment_rows_update_text_style_intervals_and_document(window, application):
    w = window
    w.request_frame = lambda: None
    panel = w.drawing.comments
    w.drawing.panel.show()
    w.drawing.inspector_tabs.setCurrentWidget(panel)
    w.doc.state = replace(w.doc.state, position=5, frame_markers=(2, 4, 9),
                          marker_notes=((2, 7, 'Arc'), (4, 3, 'Pose')))
    w.refresh()
    application.processEvents()
    assert panel.frame == 4 and panel.text.toPlainText() == 'Pose'
    intervals = panel.times
    assert w.doc.set_marker_note(4, 3, 'Plan\nlarge')
    w.refresh()
    assert panel.times is intervals
    assert panel.items.item(1).text() == '4–6   Plan large'
    styles = ((0, 4, BOLD),)
    assert w.doc.set_marker_note(4, 3, 'Plan\nlarge', styles)
    w.refresh()
    assert panel.times is intervals and panel.text.style_runs() == styles
    w.undo()
    assert panel.text.style_runs() == ()
    w.redo()
    assert panel.text.style_runs() == styles
    assert w.doc.rename_marker(4, 'Action')
    w.refresh()
    assert panel.items.item(1).text() == '4–6   Action'
    assert w.doc.set_marker_note(4, 1, 'Plan')
    w.refresh()
    assert panel.frame == 2 and panel.text.toPlainText() == 'Arc'
    assert panel.items.item(1).text() == '4   Action'
    w.undo()
    assert panel.frame == 4 and panel.text.style_runs() == styles
    w.redo()
    assert panel.frame == 2
    assert w.doc.move_marker(4, 11)
    w.refresh()
    assert [panel.items.item(i).data(Qt.UserRole) for i in range(3)] == [2, 9, 11]
    assert panel.items.item(2).text() == '11   Action'
    w.drawing.inspector_tabs.setCurrentIndex(0)
    new = Document()
    new.state = State((Segment(None, 0, 16),), position=5, frame_markers=(2, 4, 9),
                      marker_notes=((4, 8, 'Suite'),))
    w.install_doc(new)
    w.drawing.inspector_tabs.setCurrentWidget(panel)
    application.processEvents()
    assert panel.document() is new
    assert panel.frame == 4 and panel.text.toPlainText() == 'Suite'
    assert panel.text.style_runs() == ()
    assert panel.items.item(1).text() == '4–11   Suite'
    assert panel.items.item(2).text() == '9'
    w.install_doc(Document())
    assert panel.frame is None and panel.items.count() == 0 and panel.text.toPlainText() == ''
