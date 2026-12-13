# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtTest import QTest

from drawing import DrawingKey, Mark
from test_drawing import application as application, window as window
from test_tools0160 import mouse


@pytest.mark.parametrize('lane', ['audio', 'video'])
@pytest.mark.parametrize('modifier', [Qt.ControlModifier, Qt.AltModifier])
def test_key_drag_keeps_media_range_until_plain_click(window, application, lane, modifier):
    window.request_frame = lambda: None
    window.workspaces.switch('edit')
    timeline = window.timeline
    key = DrawingKey(2, 6, (Mark(),))
    window.doc.state = replace(window.doc.state, drawings=(key,), selection=(2, 6))
    window.refresh()
    timeline.selection_track = lane
    application.processEvents()

    def center(frame):
        return QPointF(timeline.x_for(frame), timeline.track_y('drawing') + 2)

    mouse(timeline, QEvent.MouseButtonPress, center(4), modifier)
    mouse(timeline, QEvent.MouseMove, center(10), modifier)
    mouse(timeline, QEvent.MouseButtonRelease, center(10), modifier)
    assert window.doc.state.drawings[0].start == 8
    assert timeline.selection_track == lane and window.doc.state.selection == (2, 6)

    mouse(timeline, QEvent.MouseButtonPress, center(10))
    QTest.keyClick(timeline, Qt.Key_Escape)
    mouse(timeline, QEvent.MouseButtonRelease, center(10))
    assert timeline.selection_track == lane and window.doc.state.selection == (2, 6)

    QTest.mouseClick(timeline, Qt.LeftButton, pos=center(10).toPoint())
    assert timeline.selection_track == 'drawing' and window.doc.state.selection is None
    window.copy_selection()
    assert window.clipboard_kind == 'drawing' and window.doc.drawing_clipboard_length == 4
