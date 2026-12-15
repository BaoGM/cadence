# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace
import pytest
from PySide6.QtWidgets import QDialog
from model import Document, Segment, compact, valid_flow_link
from test_tracks1170 import media
from test_drawing import application, window
from test_timeline200 import point
from session import write_snapshot, read_session
import flow_link

LINK = 'https://studio.example/detail/Version/123'


def project():
    doc = Document()
    doc.append_media([media('A', 24), media('A', 24)])
    return doc


def test_link_belongs_to_single_clip_and_survives_history_and_save(tmp_path):
    doc = project()
    track = doc.active_track_id
    before = doc.to_data()
    assert before['version'] < 25 and 'flow_link' not in before['state']['segments'][0]
    assert doc.set_clip_flow_link(track, 34, LINK)
    assert not doc.set_clip_flow_link(track, 34, LINK)
    assert [s.flow_link for s in doc.state.segments] == ['', LINK]
    assert not any(s.flow_link for s in doc.state.audio)
    assert doc.undo() and doc.to_data() == before
    assert doc.redo() and doc.format_version() == 25
    doc.save(tmp_path / 'clip.cadence')
    assert Document.load(tmp_path / 'clip.cadence').state.segments == doc.state.segments
    assert doc.split_at(34)
    assert [s.flow_link for s in doc.state.segments] == ['', LINK, LINK]
    assert doc.set_clip_flow_link(track, 34, '')
    assert doc.state.segments[1].flow_link == LINK
    assert doc.set_clip_flow_link(track, 30, '')
    assert doc.format_version() == before['version']


def test_flow_secondary_track_and_session(tmp_path):
    doc = project()
    assert doc.add_media_track()
    doc.append_media([media('B', 48)])
    assert doc.set_clip_flow_link(doc.active_track_id, 0, LINK)
    assert doc.state.second_track.segments[0].flow_link == LINK
    assert not doc.state.segments[0].flow_link
    path = tmp_path / 'session.json'
    write_snapshot(path, (doc.state, doc.media, doc.fps, doc.review, None, doc.dirty), {})
    assert read_session(path)[1].state.second_track.segments[0].flow_link == LINK
    assert len(compact([Segment('A',0,10), Segment('A',10,20,flow_link=LINK)])) == 2


@pytest.mark.parametrize('bad', [
    'file:///detail/Version/123', 'http://studio.example/detail/Version/123',
    'https://name@studio.example/detail/Version/123', 'https://site.test/path',
    'https://studio.example:44/detail/Version/123', LINK+'#x', LINK+'?token=x',
    LINK+'%0a', LINK+'\n', LINK+'\\', LINK+'/../', LINK+'/', None, 2, [],
])
def test_project_rejects_bad_flow_links(bad):
    if bad == LINK+'/':
        assert valid_flow_link(bad)
        return
    assert not valid_flow_link(bad)
    data = project().to_data()
    data['version'] = 25
    data['state']['segments'][0]['flow_link'] = bad
    with pytest.raises(ValueError):
        Document.from_data(data)


def test_old_format_and_hidden_audio_cannot_inject_links():
    data = project().to_data()
    data['state']['segments'][0]['flow_link'] = LINK
    with pytest.raises(ValueError):
        Document.from_data(data)
    data['version'] = 25
    data['state']['audio_segments'][0]['flow_link'] = LINK
    with pytest.raises(ValueError):
        Document.from_data(data)


@pytest.mark.parametrize('simple', [False, True])
def test_menu_requires_confirmed_open(window, application, monkeypatch, simple):
    window.workspaces.set_timeline_simple(simple)
    window.request_frame = lambda: None
    t = window.timeline
    opened = []
    monkeypatch.setattr(flow_link.QDesktopServices, 'openUrl', lambda url: opened.append(url.toString()) or True)
    def action(name):
        m = t.timeline_context_menu(point(t, 6))
        sub = next(a.menu() for a in m.actions() if a.data()=='flow')
        try:
            next(a for a in sub.actions() if a.data()==name).trigger()
        finally:
            m.deleteLater()
    def edit(dialog):
        dialog.address.setText(LINK+'?token=x')
        assert not dialog.save.isEnabled()
        dialog.address.setText(LINK+'?project_id=4')
        assert dialog.link == LINK and dialog.save.isEnabled()
        return QDialog.Accepted
    monkeypatch.setattr(flow_link.FlowDialog, 'exec', edit)
    action('flow_edit')
    assert window.doc.state.segments[0].flow_link == LINK
    monkeypatch.setattr(flow_link.FlowDialog, 'exec', lambda _: QDialog.Rejected)
    action('flow_open')
    assert not opened
    monkeypatch.setattr(flow_link.FlowDialog, 'exec', lambda _: QDialog.Accepted)
    action('flow_open')
    assert opened == [LINK]
    action('flow_remove')
    assert window.doc.state.segments[0].flow_link == ''
