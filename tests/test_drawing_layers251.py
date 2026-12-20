# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

from drawing import DrawingKey, Mark, put_key
from test_drawing import application as application, window as window


def test_stroke_preview_matches_commit_without_evicting_unrelated_drawings(window):
    d = window.drawing
    dot = Mark(points=((.27, .38, 1),), size=.08)
    keys = tuple(DrawingKey(i, i + 2, (replace(dot, color=f'#{100000 + i:06x}'),))
                 for i in range(0, 29, 3))
    state = replace(window.doc.state, drawings=keys, position=13)

    def paint(layers):
        image = QImage(640, 360, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        try:
            painter.translate(320, 180)
            d.invalidate()
            d.paint(painter, image.size(), False, accelerated=layers)
        finally:
            painter.end()
        return image

    for layers in (False, True):
        for onion in (False, True):
            d.onion.setChecked(onion)
            d.before.setValue(5)
            d.after.setValue(6)
            d.raster_cache.clear()
            window.doc.state = replace(state, position=0)
            paint(layers)
            original = (id(keys[0].marks), 640, 360, True)
            assert original in d.raster_cache.entries
            window.doc.state = state
            d.stroke_key = DrawingKey(10, 16, (dot,))
            for i in range(6):
                d.stroke = replace(dot, points=((.4, .45, .8), (.65, .5 + i * .01, 1)))
                preview = paint(layers)
                assert original in d.raster_cache.entries
                assert {k[0] for k in d.raster_cache.entries} <= {id(key.marks) for key in keys}
            edited = replace(d.stroke_key, marks=(dot, d.stroke))
            d.stroke = None
            window.doc.state = replace(state, drawings=put_key(keys, edited))
            assert paint(layers) == preview
            assert original in d.raster_cache.entries
