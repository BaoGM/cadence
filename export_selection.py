# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace

from drawing import slice_keys
from model import RATE, sample_at, slice_window, with_tracks


def selected_export_ranges(state):
    """Chronological union of the selected frames, across both tracks."""
    ranges = []
    for start, end in state.selection_ranges():
        start, end = max(0, start), min(state.length, end)
        if start >= end:
            continue
        if ranges and start <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(end, ranges[-1][1]))
        else:
            ranges.append((start, end))
    return tuple(ranges)


def selected_render_state(state, ranges):
    def selected_lane(segments):
        return tuple(part for start, end in ranges for part in slice_window(segments, start, end))

    tracks = [replace(track, segments=selected_lane(track.segments),
                      audio_segments=None if track.audio_segments is None else selected_lane(track.audio))
              for track in state.tracks]
    drawings = []
    position = 0
    for start, end in ranges:
        drawings.extend(slice_keys(state.drawings, start, end, position - start))
        position += end - start
    return replace(with_tracks(state, tracks), drawings=tuple(drawings))


def audio_blocks(pcm, ranges, fps):
    """Read the original mix; round each splice on the output frame grid."""
    frames_written = 0
    for start, end in ranges:
        first = sample_at(start, fps)
        source_count = sample_at(end, fps) - first
        output_start = sample_at(frames_written, fps)
        frames_written += end - start
        count = sample_at(frames_written, fps) - output_start
        for offset in range(0, count, RATE):
            size = min(RATE, count - offset)
            available = min(size, source_count - offset)
            chunk = pcm.read(first + offset, available)
            if available < size:
                # The two rounded intervals can differ by one sample at fractional fps.
                chunk += pcm.read(first + source_count - 1, 1)
            yield output_start + offset, chunk
