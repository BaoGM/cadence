# SPDX-License-Identifier: GPL-3.0-only
"""Native support contract. No production transport is used in this suite."""
import json
from types import SimpleNamespace
import uuid

import pytest

import diagnostics
from support_dialog import Delivery, SupportDialog
import support_ticket as ticket
from test_drawing import application


def report(**changes):
    data = dict(kind='bug', lang='fr', title='Problème', system='Windows', version='test',
                steps='étapes', expected='A', actual='B', contact='', log='journal',
                requestId=str(uuid.uuid4()))
    return dict(data, **changes)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(ticket.admin_mode, 'allowed', lambda: True)
    def forbidden(*args, **kwargs):
        pytest.fail('A network connection was attempted')
    monkeypatch.setattr(ticket.http.client, 'HTTPSConnection', forbidden)
    monkeypatch.setattr(ticket.time, 'sleep', lambda delay: None)


def test_save_bundle_keeps_originals_and_both_names(tmp_path):
    a = tmp_path / 'shot.png'
    b = tmp_path / 'other' / 'shot.png'
    b.parent.mkdir()
    a.write_bytes(b'first')
    b.write_bytes(b'second')
    data = report()
    one = ticket.save_bundle(tmp_path, data, [a,b])
    two = ticket.save_bundle(tmp_path, data, [a,b])
    assert one != two
    assert (one / 'Ticket.txt').read_text(encoding='utf-8').count('Problème') >= 1
    assert (one / 'Journal.txt').read_text(encoding='utf-8') == data['log']
    assert [file.read_bytes() for file in sorted((one/'Attachments').iterdir())] == [b'first', b'second']
    assert a.read_bytes() == b'first' and b.read_bytes() == b'second'


@pytest.mark.parametrize('bad,key', [
    ({'contact':'private'},'invalid'), ({'kind':'security'},'invalid'), ({'title':'  '},'title'),
    ({'steps':'a'*4001},'steps'), ({'title':'a\nb'},'title'), ({'log':'\x00'},'log'),
    ({'log':'a'*54999},'length'), ({'log':'a\n'*20000},'length')])
def test_preflight(bad, key):
    assert ticket.validate(report(**bad)) == key
    assert ticket.submit(report(**bad)) == ('invalid','')


def test_log_reader(tmp_path):
    path = tmp_path / 'Cadence.log'
    path.write_bytes(b'x' * (1024*1024+1) + b'end')
    with pytest.raises(ValueError):
        ticket.read_log(path)
    recent = ticket.read_log(path, recent=True)
    assert len(recent) == 40000 and recent.endswith('end')
    path.write_bytes(b'\xef\xbb\xbftext\r\nline')
    assert ticket.read_log(path) == 'text\nline'
    path.write_bytes(b'a\0b')
    with pytest.raises(ValueError):
        ticket.read_log(path)


def test_isolated_private_form_and_remove(application, tmp_path):
    dialog = SupportDialog(None, 'test')
    try:
        dialog.fields['title'].setText('public')
        dialog.kind.setCurrentIndex(1)
        dialog.fields['contact'].setText('private')
        dialog.fields['log'].setPlainText('private log')
        dialog.fields['version'].setText('private version')
        local = tmp_path/'keep.png'
        local.write_bytes(b'keep')
        dialog.files.addItem(str(local))
        dialog.kind.setCurrentIndex(0)
        data = dialog._report()
        assert 'private' not in json.dumps(data)
        assert data['title'] == 'public' and not dialog._paths()
        dialog.kind.setCurrentIndex(1)
        assert dialog._report()['contact'] == 'private'
        assert dialog._report()['title'] == ''
        dialog.files.setCurrentRow(0)
        dialog._remove()
        assert local.exists() and not dialog._paths()
    finally:
        dialog.deleteLater()


PROOF = '1234567890.' + 'a'*32 + '.' + 'b'*64
URL = 'https://github.com/BaoGM/cadence/issues/123'
PUBLIC = dict(kind='bug', reference='#123', url=URL)
PRIVATE = dict(kind='security', reference='GHSA-1234-aaaa-bbbb')


@pytest.mark.parametrize('private,reply,expected', [
    (True, PRIVATE, ('sent', PRIVATE['reference'])), (False, PUBLIC, ('sent', URL)),
    (True, PUBLIC, ('uncertain','')), (False, PRIVATE, ('uncertain','')),
    (False, dict(PUBLIC, url='https://invalid.invalid'), ('uncertain',''))])
def test_post_transport(monkeypatch, private, reply, expected):
    calls = []

    class MockHTTPS:
        def __init__(self, host, timeout):
            assert host == 'cadenceplayer.org' and timeout <= 25

        def request(self, method, endpoint, body, headers):
            assert endpoint == '/api/support.php'
            assert headers['Origin'] == 'https://cadenceplayer.org'
            assert 'Authorization' not in headers and 'Cookie' not in headers
            calls.append((method, json.loads(body) if body else {}))

        def getresponse(self):
            data = reply if len(calls) == 2 else dict(challenge=PROOF)
            return SimpleNamespace(status=201 if len(calls)==2 else 200,
                                   headers=SimpleNamespace(get_content_type=lambda:'application/json'),
                                   read=lambda n:json.dumps(data).encode())

        def close(self):
            pass

    monkeypatch.setattr(ticket.http.client, 'HTTPSConnection', MockHTTPS)
    data = report(kind='security', expected='', contact='private') if private else report()
    assert ticket.submit(data) == expected
    assert calls == [('GET', {}), ('POST', dict(data, challenge=PROOF, website=''))]


@pytest.mark.parametrize('mode,code', [('offline','unavailable'), ('late','uncertain'), ('quota','rate_limited'),
                                      ('redirect','uncertain'), ('local','saved'), ('online','sent')])
def test_delivery_saves_before_network_no_blind_retry(tmp_path, monkeypatch, mode, code):
    calls = []
    secret_path = tmp_path/'local-only.txt'
    secret_path.write_text('local-only')

    def request(payload=None):
        calls.append(payload)
        assert next(tmp_path.glob('Cadence-*/Ticket.txt')).exists()
        assert 'local-only' not in json.dumps(payload)
        if mode == 'offline':
            raise OSError()
        if not payload:
            return 200, {'challenge': PROOF}
        if mode == 'late':
            raise TimeoutError()
        if mode == 'redirect':
            return 302, {}
        if mode == 'quota':
            return 429, {'error':'rate_limited'}
        return 201, PUBLIC

    monkeypatch.setattr(ticket, '_request', request)
    data = report()
    job = Delivery(tmp_path, data, [secret_path], data if mode != 'local' else None, None)
    job.run()
    assert job.code == code
    assert (job.folder/'Ticket.txt').exists()
    assert (job.folder/'GitHub.txt').exists() == (mode=='online')
    assert len(calls) == (0 if mode=='local' else 1 if mode=='offline' else 2)


def test_no_send_after_local_failure(tmp_path):
    job = Delivery(tmp_path, report(), [tmp_path/'missing.png'], report(), None)
    job.run()
    assert job.folder is None and job.code == 'write'


def test_aggregated_preview_stats_and_bounded_logs(monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO)
    window = SimpleNamespace(frame_cache=SimpleNamespace(bytes=123, budget=456),
                             doc=SimpleNamespace(state=SimpleNamespace(position=14)))
    monkeypatch.setattr(diagnostics, '_events', None)
    stats = diagnostics.PreviewStats(window)
    events = diagnostics.EventBuffer()
    try:
        monkeypatch.setattr(diagnostics, '_events', events)
        for i in range(1200):
            diagnostics.trace('Step %d',i)
            stats.request()
            stats.ready(i%2==0)
        assert len(events.pending) <= 256
        stats.flush()
    finally:
        events.close()
    assert 'Step 1199' in caplog.text
    assert 'requests=1200 ready=600 stale=600' in caplog.text


def test_dialog_private_send_waits_for_local_copy(application, monkeypatch, tmp_path):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    calls = []

    def request(payload=None):
        calls.append(payload)
        assert next(tmp_path.glob('Cadence-*/Ticket.txt')).exists()
        return (201, PRIVATE) if payload else (200, {'challenge': PROOF})

    monkeypatch.setattr(ticket, '_request', request)
    monkeypatch.setattr(QMessageBox, 'exec', lambda box: 0)
    dialog = SupportDialog(None, 'test')
    dialog.kind.setCurrentIndex(1)
    dialog.fields['title'].setText('private report')
    dialog.fields['steps'].setPlainText('steps')
    dialog.fields['actual'].setPlainText('actual')
    dialog.fields['contact'].setText('contact')
    dialog.path.setText(str(tmp_path))
    dialog.show()
    application.processEvents()
    assert not calls
    from support_dialog import GitHubPreview
    def confirm(preview):
        assert not preview.include.isChecked()
        preview.accept()
        return preview.result()
    monkeypatch.setattr(GitHubPreview, 'exec', confirm)
    dialog.send.click()
    job = dialog.job
    assert job is not None
    dialog.reject()
    assert dialog.isVisible()
    assert job.wait(5000)
    QTest.qWait(20)
    assert dialog.job is None and not dialog.isVisible()
    assert len(calls) == 2 and calls[1]['kind'] == 'security' and calls[1]['contact'] == 'contact'
    assert next(tmp_path.glob('Cadence-*/GitHub.txt')).read_text().strip() == PRIVATE['reference']
    dialog.deleteLater()
