# SPDX-License-Identifier: GPL-3.0-only
"""Local support bundles and the public cadenceplayer.org form contract."""

from datetime import datetime
import admin_mode
import http.client
import json
import logging
from pathlib import Path
import re
import shutil
import tempfile
import time

HOST = 'cadenceplayer.org'
ENDPOINT = '/api/support.php'
LIMITS = dict(title=160, version=40, system=120, steps=4000, expected=3000,
              actual=6000, contact=250, log=55000)
LABELS = {
    'title': ('Titre du problème', 'Issue title'),
    'version': ('Version de Cadence', 'Cadence version'),
    'system': ('Système et version', 'Operating system and version'),
    'steps': ('Étapes pour reproduire', 'Steps to reproduce'),
    'expected': ('Résultat attendu', 'Expected result'),
    'actual': ('Résultat observé', 'Actual result'),
    'impact': ('Description et impact de la faille', 'Vulnerability description and impact'),
    'contact': ('Contact privé (facultatif)', 'Private contact (optional)'),
    'log': ('Journal (facultatif)', 'Log (optional)'),
    'security': ('Faille · privé', 'Vulnerability · private'),
    'bug': ('Problème · public', 'Issue · public'),
    'suggestion': ('Suggestion', 'Suggestion'),
    'idea': ('Titre de la suggestion', 'Suggestion title'),
    'context': ('Contexte d’utilisation', 'Use case'),
    'proposal': ('Amélioration proposée', 'Proposed change'),
    'benefit': ('Bénéfice attendu', 'Expected benefit'),
}


def label(report, key):
    if report['kind'] == 'suggestion':
        key = {'title':'idea', 'steps':'context', 'actual':'proposal', 'expected':'benefit'}.get(key, key)
    if key == 'actual' and report['kind'] == 'security':
        key = 'impact'
    return LABELS[key][report['lang'] == 'en']


def for_github(report):
    # The current public endpoint accepts public issues and private advisories.
    if report['kind'] != 'suggestion':
        return dict(report)
    return dict(report, kind='bug', title='[Suggestion] ' + report['title'],
                **{key:label(report,key) + ' · ' + report[key] for key in ('steps','actual','expected')})

def validate(report):
    private = report['kind'] == 'security'
    unused = 'expected' if private else 'contact'
    if report['kind'] not in ('bug', 'security', 'suggestion') or report[unused]:
        return 'invalid'
    size = 0
    for key, limit in LIMITS.items():
        value = report[key]
        if not value.strip() and key not in ('log', 'contact', unused):
            return key
        if len(value) > limit or re.search(r'[\x00-\x08\x0b-\x1f\x7f]', value):
            return key
        if key == 'title' and '\n' in value:
            return key
        size += len(value)
    # The server indents every line for GitHub Markdown, then checks the rendered size.
    if size + 7 > 55000 or size + 4 * sum(report[key].count('\n') for key in LIMITS) > 59500:
        return 'length'
    return None


def read_log(path, recent=False):
    path = Path(path)
    if path.suffix.lower() not in ('.log', '.txt') or not path.is_file():
        raise ValueError('invalid')
    with path.open('rb') as stream:
        if recent:
            stream.seek(max(0, stream.seek(0, 2) - 160000))
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or b'\0' in raw:
        raise ValueError('invalid')
    text = raw.decode('utf-8-sig', 'replace').replace('\r\n', '\n').replace('\r', '\n')
    return text[-40000:] if recent else text


def save_bundle(parent, report, files):
    Path(parent).mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=datetime.now().strftime('Cadence-%Y%m%d-%H%M%S-'), dir=parent))
    body = [label(report, report['kind']), report['requestId']]
    for key in LIMITS:
        if report[key]:
            body.append(label(report, key) + '\n' + report[key])
    with (folder / 'Ticket.txt').open('x', encoding='utf-8') as stream:
        stream.write('\n\n'.join(body) + '\n')
    if report['log']:
        with (folder / 'Journal.txt').open('x', encoding='utf-8') as stream:
            stream.write(report['log'])
    # Keep untouched local files separate from the reviewed text sent to GitHub.
    if files:
        copies = folder / 'Attachments'
        copies.mkdir()
        for index, file in enumerate(files, 1):
            source = Path(file)
            if not source.is_file():
                raise OSError('Attachment unavailable')
            with source.open('rb') as incoming, (copies / f'{index:02d}-{source.name}').open('xb') as outgoing:
                shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
    return folder


def _request(payload=None):
    # A direct TLS connection never follows redirects or forwards browser credentials.
    conn = http.client.HTTPSConnection(HOST, timeout=22 if payload else 6)
    headers = {'Accept': 'application/json', 'Origin': 'https://' + HOST}
    body = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    try:
        conn.request('POST' if payload else 'GET', ENDPOINT, body, headers)
        response = conn.getresponse()
        raw = response.read(8193)
        if len(raw) > 8192 or response.headers.get_content_type() != 'application/json':
            raise ValueError('Unexpected response')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('Unexpected response')
        return response.status, data
    finally:
        conn.close()


def submit(report):
    if validate(report):
        return 'invalid', ''
    report = for_github(report)
    if validate(report):
        return 'invalid', ''
    if not admin_mode.allowed():
        return 'denied', ''
    sending = False
    try:
        status, result = _request()
        proof = result.get('challenge')
        if status != 200 or not isinstance(proof, str) or not re.fullmatch(r'\d{10}\.[0-9a-f]{32}\.[0-9a-f]{64}', proof):
            return 'unavailable', ''
        time.sleep(2.1)  # Server proof must be at least two seconds old.
        if not admin_mode.allowed():
            return 'denied', ''
        sending = True
        status, result = _request(dict(report, challenge=proof, website=''))
        if status != 201:
            code = result.get('error')
            return (code if code in ('rate_limited', 'invalid', 'challenge', 'unavailable') else 'uncertain'), ''
        ref = result.get('reference')
        if result.get('kind') == report['kind'] and isinstance(ref, str):
            if report['kind'] == 'security' and re.fullmatch(r'GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}', ref):
                return 'sent', ref
            if (report['kind'] == 'bug' and re.fullmatch(r'#[1-9][0-9]*', ref)
                    and result.get('url') == 'https://github.com/BaoGM/cadence/issues/' + ref[1:]):
                return 'sent', result['url']
    except (OSError, ValueError, RecursionError, http.client.HTTPException) as exc:
        logging.warning('Support connection failure: post=%s type=%s', sending, type(exc).__name__)
    return ('uncertain' if sending else 'unavailable'), ''
