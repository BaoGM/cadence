# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import dataclass, replace
from bisect import bisect_right
from itertools import groupby

from drawing import insert_keys, overlay_keys, remove_key_range, slice_keys


@dataclass(frozen=True)
class Marker:
    start: int
    end: int
    name: str
    text: str
    styles: tuple


def markers_in_export(markers, ranges):
    """Map original marker spans onto the joined, chronological export ranges."""
    starts = []
    offsets = []
    length = 0
    for start, end in ranges:
        starts.append(start)
        offsets.append(length)
        length += end - start

    def output_frame(frame):
        index = bisect_right(starts, frame) - 1
        if index < 0:
            return 0
        return offsets[index] + min(frame, ranges[index][1]) - starts[index]

    result = []
    for marker in markers:
        start, end = output_frame(marker.start), output_frame(marker.end)
        if start < end:
            result.append(replace(marker, start=start, end=end))
    return tuple(result)


def combine_markers(markers):
    from review_format import text_units
    combined = []
    for frame, group in groupby(sorted(markers, key=lambda m: m.start), key=lambda m: m.start):
        first, *others = group
        if not others:
            combined.append(first)
            continue
        names, bodies, styles = [], [], []
        end = first.end
        offset = 0
        for marker in (first, *others):
            end = max(end, marker.end)
            if marker.name and marker.name not in names:
                names.append(marker.name)
            if marker.text and marker.text not in bodies:
                styles.extend((a + offset, b + offset, mask) for a,b,mask in marker.styles)
                bodies.append(marker.text)
                offset += text_units(marker.text) + 2
        combined.append(Marker(frame, end, ' / '.join(names), '\n\n'.join(bodies), tuple(styles)))
    return combined


@dataclass(frozen=True)
class Annotations:
    drawings: tuple = ()
    markers: tuple = ()

    @classmethod
    def from_state(cls, state):
        names, styles = dict(state.marker_names), dict(state.marker_styles)
        notes = {f:(d,text) for f,d,text in state.marker_notes}
        markers = []
        for frame in state.frame_markers:
            duration, text = notes.get(frame, (1, ''))
            markers.append(Marker(frame, frame+duration, names.get(frame,''), text, styles.get(frame,())))
        return cls(state.drawings, tuple(markers))

    def apply(self, state):
        markers = combine_markers(self.markers)
        return replace(state, drawings=self.drawings, frame_markers=tuple(m.start for m in markers),
                       marker_names=tuple((m.start,m.name) for m in markers if m.name),
                       marker_notes=tuple((m.start,m.end-m.start,m.text) for m in markers if m.text or m.end-m.start > 1),
                       marker_styles=tuple((m.start,m.styles) for m in markers if m.styles))

    def slice(self, start, end, offset=0):
        return Annotations(slice_keys(self.drawings,start,end,offset), slice_keys(self.markers,start,end,offset))

    def remove(self, start, end, ripple=False):
        drawings = remove_key_range(self.drawings,start,end,ripple)
        if not ripple:
            return Annotations(drawings,remove_key_range(self.markers,start,end))
        def mapped(frame):
            return frame - max(0,min(end,frame)-start)
        markers = tuple(replace(m,start=mapped(m.start),end=mapped(m.end)) for m in self.markers
                        if m.start<start or m.end>end)
        return Annotations(drawings,markers)

    def insert(self, at, size, block=None):
        if not size:
            return self
        block = block or Annotations()
        return Annotations(insert_keys(self.drawings,at,size,block.drawings), insert_keys(self.markers,at,size,block.markers))

    def overlay(self, other):
        return Annotations(overlay_keys(self.drawings,other.drawings), self.markers+other.markers)
