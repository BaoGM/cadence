# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace
import json

import pytest

from model import MAX_MEDIA_TRACKS, Document, Segment, locate, track_state, with_tracks
from test_tracks1170 import media


def five_tracks():
    doc = Document()
    for i in range(1, 6):
        if i > 1:
            assert doc.add_media_track()
        assert doc.append_media([media(f'clip-{i}', i * 10)])
    return doc, tuple(t.info.id for t in doc.state.tracks)


def test_add_limit_undo_and_reuse_vacant_name():
    doc = Document()
    assert MAX_MEDIA_TRACKS == 5
    for number in range(2, 6):
        assert doc.add_media_track()
        assert doc.active_track == doc.state.tracks[-1]
        assert doc.selected_track_ids == (doc.active_track_id,)
        assert doc.active_track.info.name == f'Piste {number}'
    full = doc.state
    assert len({t.info.id for t in full.tracks}) == 5
    assert not doc.add_media_track()
    assert doc.state is full and len(doc.undo_stack) == 4
    assert doc.undo() and len(doc.state.tracks) == 4
    assert doc.active_track_id in {t.info.id for t in doc.state.tracks}
    assert doc.redo() and doc.state == full
    removed = full.tracks[2].info
    assert doc.remove_media_track(removed.id)
    assert doc.add_media_track()
    assert doc.active_track.info.name == removed.name and doc.active_track_id != removed.id
    with pytest.raises(ValueError):
        with_tracks(full, (*full.tracks, doc.active_track))


def test_reorder_and_edit_non_adjacent_tracks_atomically():
    doc, ids = five_tracks()
    assert doc.reorder_media_track(ids[4], -4)
    assert doc.state.tracks[0].info.id == doc.active_track_id == ids[4]
    assert doc.state.second_track.info.id == ids[0]
    assert not doc.reorder_media_track(ids[4], -1)
    doc.select_track(ids[1], extend=True)
    doc.select_track(ids[3], extend=True)
    doc.select(2, 6)
    original = doc.state
    assert doc.cut() == 4
    assert [t.length for t in doc.state.tracks] == [46, 10, 16, 30, 36]
    assert set(doc.track_clipboards) == {ids[4], ids[1], ids[3]}
    assert doc.undo() and doc.state == original
    assert doc.redo() and doc.paste()
    assert doc.state.tracks == original.tracks
    proxy = track_state(doc.state, doc.state.tracks[-1])
    assert proxy.tracks == (doc.state.tracks[-1],) and not proxy.extra_tracks


@pytest.mark.parametrize('copy', [True, False])
def test_transfer_between_distant_tracks(copy):
    doc, ids = five_tracks()
    original = doc.state
    assert doc.transfer_media(ids[4], ids[0], 34, 39, 5, copy=copy)
    result = doc.state
    assert doc.selected_track_ids == (ids[0],)
    assert result.tracks[1:4] == original.tracks[1:4]
    assert result.tracks[4].length == (50 if copy else 45)
    assert result.tracks[0].length == 15
    for lane in (result.segments, result.audio):
        assert locate(lane, 8) == ('clip-5', 37)
    assert doc.undo() and doc.state == original
    assert doc.redo() and doc.state == result


def test_project_and_session_preserve_fifth_track_and_global_ranges(tmp_path):
    from session import read_session, write_snapshot
    doc, ids = five_tracks()
    doc.enable_track_audio(ids[3], False)
    doc.expand_track_audio(ids[4], True)
    doc.exposure(1.5)
    doc.set_track_effect('Flip', flip_v=True, audio_segments=(Segment('clip-5', 0, 14),))
    doc.state = replace(doc.state, position=47, frame_markers=(48,), loop_range=(44, 50),
                        selection=(43, 49), selected_clips=((ids[4], 43, 49),))
    doc.review = {'reference_track': ids[3]}
    path = tmp_path / 'project.cadence'
    doc.save(path)
    assert doc.format_version() == 24
    snapshot = tmp_path / 'session.json'
    write_snapshot(snapshot, (doc.state, doc.media, doc.fps, doc.review, str(path), False), {})
    payload, recovered = read_session(snapshot)
    assert payload['document']['version'] == 24
    for loaded in (Document.load(path), recovered):
        assert loaded.state == doc.state and loaded.review == doc.review
        assert loaded.media == doc.media and not loaded.dirty
        assert loaded.selected_track_ids == (ids[4],)
        assert loaded.active_track_id == ids[4]
        assert loaded.state.length == 50 and loaded.state.independent_ends


def test_only_three_or_more_tracks_require_project_format_24():
    doc, ids = five_tracks()
    for identity in reversed(ids[2:]):
        assert doc.format_version() == 24
        assert doc.remove_media_track(identity)
    for version in (16, 11):
        data = doc.to_data()
        assert data['version'] == version and 'extra_tracks' not in data['state']
        assert Document.from_data(data).state == doc.state
        assert doc.remove_media_track(doc.state.tracks[-1].info.id)


@pytest.mark.parametrize('case', ['overflow', 'duplicate', 'orphan', 'video', 'audio', 'old', 'future'])
def test_invalid_track_data_is_rejected(case):
    doc, ids = five_tracks()
    data = json.loads(json.dumps(doc.to_data()))
    state = data['state']
    extra = state['extra_tracks']
    if case == 'overflow':
        extra.append(dict(info=dict(id='six', name='Piste 6'), segments=[]))
    elif case == 'duplicate':
        extra[-1]['info']['id'] = ids[2]
    elif case == 'orphan':
        del state['second_track']
    elif case == 'video':
        extra[-1]['segments'][0]['end'] = 51
    elif case == 'audio':
        extra[-1]['audio_segments'][0]['media'] = 'unknown'
    else:
        data['version'] = 23 if case == 'old' else 25
    with pytest.raises(ValueError):
        Document.from_data(data)
