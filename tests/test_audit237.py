# SPDX-License-Identifier: GPL-3.0-only
import csv
from types import SimpleNamespace

import pytest

from media_inputs import local_input_args
from preferences import write_file
from project_io import read_object
from review_csv import load_csv, write_csv
from timeline_annotations import Marker


@pytest.mark.parametrize('text', ['+3 images', '-2 images', '= pose', '@note', '   = pose', '\tpréservé', '\nNote', '＝ début'])
def test_plain_text_reviews_and_roundtrip(tmp_path, text):
    path = tmp_path / 'notes.csv'
    markers = [Marker(1, 3, '+contact', text, ()), Marker(3, 5, 'Arc', 'A, "B"\nC', ())]
    write_csv(path, SimpleNamespace(fps=24), markers=markers)
    with path.open(encoding='utf-8-sig', newline='') as stream:
        raw = list(csv.DictReader(stream))
    assert raw[0]['Notes'] == '\t' + text
    assert raw[0]['Subject'] == '\t+contact'
    assert raw[1]['Notes'] == markers[1].text
    kind, rows = load_csv(path)
    assert kind == 'cadence'
    assert [(r['Subject'], r['Notes']) for r in rows] == [(m.name, m.text) for m in markers]


def test_external_csv_preserves_existing_tab(tmp_path):
    path = tmp_path / 'external.csv'
    path.write_text('Frame,Notes,Duration,Subject,FPS\n1,\ttexte,2,Plan,24\n', encoding='utf8')
    assert load_csv(path)[1][0]['Notes'] == '\ttexte'


def test_settings_are_bounded_and_do_not_reuse_another_temporary_file(tmp_path):
    path = tmp_path / 'profile.json'
    other = tmp_path / 'profile.json.tmp'
    other.write_text('unrelated')
    write_file(path, {'name': 'dessin'})
    assert read_object(path) == {'name': 'dessin'}
    assert other.read_text() == 'unrelated'
    with pytest.raises(ValueError):
        read_object(path, 3)
    path.write_text('[]')
    with pytest.raises(ValueError):
        read_object(path)
    path.write_text('[' * 5000 + ']' * 5000)
    with pytest.raises(ValueError):
        read_object(path)


def test_playlists_refuse_unreadable_saves_without_losing_previous_list(tmp_path, monkeypatch):
    import playlist_store as lib
    path = tmp_path / 'playlists.json'
    store = lib.PlaylistStore(path)
    store.create('Animatique')
    previous = path.read_bytes()
    monkeypatch.setattr(lib, 'LIBRARY_BYTES', len(previous) + 1)
    with pytest.raises(ValueError):
        store.create('Deuxième')
    assert path.read_bytes() == previous and store.entries == lib.PlaylistStore(path).entries
    assert list(tmp_path.iterdir()) == [path]
    monkeypatch.setattr(lib, 'MAX_ENTRIES', 1)
    with pytest.raises(ValueError):
        store.create('Troisième')
    assert path.read_bytes() == previous


def test_local_decoder_options_are_scoped_to_every_input():
    args = local_input_args(['-i','a.mov','-i','b.wav','-threads','3','out.mp4'])
    inputs = [i for i,t in enumerate(args) if t == '-i']
    assert len(inputs) == 2
    for i in inputs:
        assert args[i-4:i] == ['-thread_type:v','frame','-protocol_whitelist','file']
    assert args[-3:] == ['-threads','3','out.mp4']


def test_endpoint_limit(tmp_path):
    from integrations.cadence_runtime import read_json
    path = tmp_path / 'endpoint.json'
    path.write_text('{"host":"maya"}')
    assert read_json(path)['host'] == 'maya'
    with pytest.raises(ValueError):
        read_json(path, limit=3)


def test_update_state_roundtrip_and_limit(tmp_path, monkeypatch):
    import update_store
    state = {'active':'2.0.36','pending':'2.0.37'}
    update_store.write_state(tmp_path, state)
    assert update_store.read_state(tmp_path) == state
    monkeypatch.setattr(update_store, 'STATE_BYTES', 2)
    with pytest.raises(ValueError):
        update_store.write_state(tmp_path, state)
    with pytest.raises(ValueError):
        update_store.read_state(tmp_path)
