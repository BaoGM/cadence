# SPDX-License-Identifier: GPL-3.0-only
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from functools import cached_property
from itertools import accumulate
from threading import Lock


class _SegmentLookup:
    def __init__(self, segments):
        self.segments = segments

    @cached_property
    def ends(self):
        return tuple(accumulate(s.length for s in self.segments))

    @cached_property
    def sources(self):
        return dict.fromkeys(s.media for s in self.segments if s.media is not None).keys()

    @cached_property
    def audible_keys(self):
        return tuple(dict.fromkeys(s.media for s in self.segments if s.media is not None and not s.muted))


class SegmentIndex:
    """Bounded, shared by frame lookup, audio preparation and timeline painting."""
    def __init__(self, capacity=1):
        self.capacity = capacity
        self._recent = OrderedDict()
        self._lock = Lock()

    def get(self, segments):
        if not isinstance(segments, tuple):
            return _SegmentLookup(segments)
        # Hashing the tuple itself would scan every clip on every frame.
        key = id(segments)
        with self._lock:
            found = self._recent.get(key)
            if found is not None and found.segments is segments:
                self._recent.move_to_end(key)
                return found
            result = self._recent[key] = _SegmentLookup(segments)
            if len(self._recent) > self.capacity:
                self._recent.popitem(last=False)
            return result

    def clear(self):
        with self._lock:
            self._recent.clear()

    def length(self, segments):
        if len(segments) < 16:
            return sum(s.length for s in segments)
        return self.get(segments).ends[-1]

    def visible(self, segments, start, end):
        ends = self.get(segments).ends
        # The painter includes cuts exactly at an edge, unlike a frame lookup.
        index = bisect_left(ends, start)
        at = ends[index-1] if index else 0
        while index < len(segments) and at <= end:
            yield index, at, segments[index]
            at = ends[index]
            index += 1


def visible_keys(keys,start,end):
    first=bisect_left(keys,start,key=lambda k:k.end)
    last=bisect_right(keys,end,key=lambda k:k.start)
    for index in range(first,last): yield keys[index]
