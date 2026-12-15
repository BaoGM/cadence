# SPDX-License-Identifier: GPL-3.0-only
import json
from pathlib import Path
import pytest
from PySide6.QtWidgets import QDialog, QMessageBox
import admin_mode
import support_ticket as ticket
from support_dialog import SupportDialog, GitHubPreview, Delivery
from test_drawing import application, window
from test_support238 import report, PROOF, PUBLIC, URL
from preferences import ShortcutDialog, load_preferences, save_preferences, preference_path


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv('CADENCE_PREFS', str(tmp_path/'preferences.json'))
    monkeypatch.setattr(admin_mode,'allowed',lambda:False)
    monkeypatch.setattr(ticket.time,'sleep',lambda delay:None)
    def unexpected(*args,**kwargs):
        pytest.fail('unexpected network request')
    monkeypatch.setattr(ticket.http.client,'HTTPSConnection',unexpected)
    monkeypatch.setattr(QMessageBox,'exec',lambda box:0)


def test_update_preference_checked_at_save(window, monkeypatch):
    monkeypatch.setattr(admin_mode,'allowed',lambda:True)
    prior = dict(window.preferences,auto_update_check=False)
    save_preferences(prior)
    dlg=ShortcutDialog(window.action_registry,prior,window)
    assert dlg.auto_update_check.isEnabled() and dlg.update_previews.isEnabled()
    dlg.auto_update_check.setChecked(True)
    monkeypatch.setattr(admin_mode,'allowed',lambda:False)
    dlg.update_previews.setChecked(False)
    dlg.accept()
    assert not dlg.result_data['auto_update_check']
    assert dlg.result_data['update_previews']
    assert not json.loads(preference_path().read_bytes())['auto_update_check']
    dlg=ShortcutDialog(window.action_registry,dlg.result_data,window)
    assert not dlg.auto_update_check.isEnabled() and not dlg.update_previews.isEnabled()
    dlg.auto_update_check.setChecked(True)
    assert not dlg.collect()['auto_update_check']
    save_preferences(dict(prior,auto_update_check=True))
    assert not load_preferences(window.action_registry)['auto_update_check']
    monkeypatch.setattr(admin_mode,'allowed',lambda:True)
    save_preferences(dict(prior,auto_update_check=True))
    assert load_preferences(window.action_registry)['auto_update_check']


def test_delivery_rechecks_after_local_copy(tmp_path):
    data = report()
    job = Delivery(tmp_path, data, [], data, None)
    job.run()
    assert job.code=='denied' and (job.folder/'Ticket.txt').is_file()
    assert ticket.submit(data)==('denied','')


def test_revoked_after_challenge(monkeypatch):
    calls=[]
    def request(payload=None):
        calls.append(payload)
        monkeypatch.setattr(admin_mode,'allowed',lambda:False)
        return 200,{'challenge':PROOF}
    monkeypatch.setattr(admin_mode,'allowed',lambda:True)
    monkeypatch.setattr(ticket,'_request',request)
    assert ticket.submit(report())==('denied','')
    assert calls==[None]


def test_standard_user_local_suggestion(application,tmp_path):
    dialog=SupportDialog(None,'test')
    dialog.kind.setCurrentIndex(1)
    dialog.fields['contact'].setText('private')
    dialog.kind.setCurrentIndex(2)
    assert not dialog.send.isEnabled() and dialog._report()['contact']==''
    dialog.fields['title'].setText('suggestion 1')
    dialog.kind.setCurrentIndex(0)
    assert not dialog._report()['title']
    dialog.kind.setCurrentIndex(2)
    dialog.path.setText(str(tmp_path))
    dialog.send.setEnabled(True)
    dialog._start(True)
    assert dialog.job is None
    dialog._start(False)
    job=dialog.job
    assert job.wait(10000)
    application.processEvents()
    saved=(job.folder/'Ticket.txt').read_text('utf8')
    assert 'suggestion 1' in saved and 'private' not in saved and job.code=='saved'
    dialog.deleteLater()


@pytest.mark.parametrize('action',['cancel','confirm','revoked','include'])
def test_suggestion_preview(application,monkeypatch,tmp_path,action):
    sent=[]
    def request(payload=None):
        sent.append(payload)
        return (201,PUBLIC) if payload else (200,{'challenge':PROOF})
    monkeypatch.setattr(ticket,'_request',request)
    monkeypatch.setattr(admin_mode,'allowed',lambda:True)
    dialog=SupportDialog(None,'test')
    dialog.kind.setCurrentIndex(2)
    dialog.path.setText(str(tmp_path))
    dialog.fields['title'].setText('sensitive')
    for key in ('steps','actual','expected','log'):
        dialog.fields[key].setPlainText('local log' if key=='log' else key)
    file=tmp_path/'local-file.png'
    file.write_bytes(b'local')
    dialog.files.addItem(str(file))
    def confirm(preview):
        assert not sent and not preview.include.isChecked()
        if action=='cancel': return QDialog.Rejected
        preview.fields['title'].setText('approved')
        if action=='include':
            preview.include.setChecked(True)
            preview.log.setPlainText('reviewed text')
        if action=='revoked':monkeypatch.setattr(admin_mode,'allowed',lambda:False)
        preview.accept()
        return preview.result()
    monkeypatch.setattr(GitHubPreview,'exec',confirm)
    dialog.send.click()
    job=dialog.job
    if action in ('cancel','revoked'):
        assert job is None and not sent
    else:
        assert job.wait(10000)
        application.processEvents()
        assert job.code=='sent' and job.receipt==URL
        assert sent[0] is None and len(sent)==2
        assert sent[1]['title']=='[Suggestion] approved' and sent[1]['kind']=='bug'
        assert sent[1]['log']==('reviewed text' if action=='include' else '')
        assert all(word not in json.dumps(sent) for word in ('sensitive','local log','local-file.png'))
        assert (job.folder/'Journal.txt').read_text()=='local log'
        assert (job.folder/'Attachments/01-local-file.png').read_bytes()==b'local'
    dialog.deleteLater()
