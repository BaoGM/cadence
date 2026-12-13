# SPDX-License-Identifier: GPL-3.0-only
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import zipfile

from audit_release import audit
from build_installer import build
from build_inputs import SOURCE, sha256, source_identity, verify_tree
from release_privacy import check_file, check_name, check_zip


def archive(path, files):
    for name, file in files.items():
        check_name(name)
        if file.suffix.lower() not in ('.zip', '.gz', '.xz', '.bz2', '.7z', '.whl', '.zst'):
            check_file(file, name)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as target:
        for name, file in sorted(files.items()):
            stored = file.suffix.lower() in ('.zip', '.gz', '.xz', '.bz2', '.7z')
            target.write(file, name, compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(path) as target:
        if target.testzip() is not None:
            raise RuntimeError(f'Invalid archive: {path.name}')


def validate_build(directory, payload):
    evidence = json.loads((directory / 'verification.json').read_text(encoding='utf-8'))
    identity = source_identity()
    if evidence['status'] != 'passed' or evidence['source']['source_sha256'] != identity['source_sha256']:
        raise ValueError('Build validation does not match current sources')
    verify_tree(payload, evidence['payload'])
    if sha256(directory / 'pytest.xml') != evidence['pytest_xml_sha256']:
        raise ValueError('Changed test report')
    for language in ('fr', 'en'):
        result_file = directory / f'smoke-{language}/result.json'
        if sha256(result_file) != evidence['smoke'][language]:
            raise ValueError('Changed executable test report')
        result = json.loads(result_file.read_text(encoding='utf-8'))
        if result['status'] != 'passed' or not result['frozen'] or result['language'] != language:
            raise ValueError(f'Executable self-test failed: {language}')
        for feature in ('native_mixed_rates', 'background_audio', 'reference_sequence', 'timecode_overlay', 'native_pixels'):
            if not result.get(feature):
                raise ValueError(f'Missing executable test: {feature}')
    return evidence, identity


def checked_version(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}', value):
        raise ValueError('Unexpected release version')
    return value


def ci_paths(output, version):
    prefix = 'Cadence-' + checked_version(version) + '-'
    names = ('Setup.exe', 'Windows.zip', 'sources.zip', 'third-party-sources.zip',
             'sha256.json', 'provenance.json')
    paths = [output / (prefix + suffix) for suffix in names]
    if any(p.is_symlink() or p.is_junction() or not p.is_file() or not p.stat().st_size for p in paths):
        raise ValueError('Missing or linked CI artifact')
    return '\n'.join('dist/unsigned/' + p.name for p in paths)


def main():
    parser = argparse.ArgumentParser(description='Package verified unsigned Cadence artifacts.')
    parser.add_argument('--build-dir', type=Path, default=SOURCE / '.build')
    parser.add_argument('--dependency-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=SOURCE / 'dist/unsigned')
    parser.add_argument('--compiler', type=Path)
    parser.add_argument('--sign-update', choices=('preview','stable'), help='Sign the portable update descriptor with the release operator’s Windows key.')
    parser.add_argument('--web-demo', type=Path, help='Public standalone HTML demo archive with bundled demonstration media.')
    args = parser.parse_args()
    if os.getenv('GITHUB_ACTIONS') == 'true' and (args.sign_update or args.web_demo):
        parser.error('The unsigned build cannot sign updates or attach a demo')
    directory, output = args.build_dir.resolve(), args.output.resolve()
    payload = directory / 'dist/Cadence'
    evidence, identity = validate_build(directory, payload)
    lock = json.loads((SOURCE / 'packaging/third-party.lock.json').read_text(encoding='utf-8'))
    verify_tree(args.dependency_root, lock['files'])
    version = checked_version(evidence['version'])
    output.mkdir(parents=True, exist_ok=True)
    stage = directory / 'release/Cadence'
    if stage.exists():
        raise FileExistsError(f'Use a fresh release staging directory: {stage}')
    shutil.copytree(payload, stage)
    shutil.copytree(args.dependency_root / 'Notices', stage / 'Licences')
    shutil.copyfile(SOURCE / 'COPYING.txt', stage / 'Licences/Cadence-GPLv3.txt')
    shutil.copyfile(SOURCE / 'LICENSING.txt', stage / 'Licences/Cadence-NOTICE.txt')
    third = output / f'Cadence-{version}-third-party-sources.zip'
    archive(third, {name: args.dependency_root / name for name in lock['files']})
    sources = output / f'Cadence-{version}-sources.zip'
    archive(sources, {f'cadence/{name}': SOURCE / name for name in identity['files']})
    shutil.copyfile(sources, stage / 'Licences/Cadence-sources.zip')
    (stage / 'Licences/THIRD-PARTY-SOURCES.txt').write_text(
        f'Third-party sources / Sources tierces\n\n{third.name}\nSHA256: {sha256(third)}\n\n'
        'Offer this archive beside the binaries, at the same download location and at no additional charge. '
        'It contains the sources, recipes, patches and original notices of bundled libraries. '
        'It is not needed to run Cadence.\n\n'
        'Proposer cette archive avec les binaires, au même emplacement de téléchargement, sans frais supplémentaires. '
        'Elle contient les sources, recettes, correctifs et notices originales des bibliothèques livrées. '
        'Elle ne sert pas à exécuter Cadence.\n', encoding='utf-8')
    (stage / 'Associer Cadence.cmd').write_bytes(b'@echo off\r\nstart "" "%~dp0Cadence.exe" --register-associations\r\n')
    compatibility = stage / '_internal'
    compatibility.mkdir(exist_ok=True)
    (compatibility / 'layout.txt').write_text('_internal-' + version + '\n', encoding='ascii')
    report = audit(stage)
    portable = output / f'Cadence-{version}-Windows.zip'
    archive(portable, {f'Cadence/{f.relative_to(stage).as_posix()}': f for f in stage.rglob('*') if f.is_file()})
    if not args.sign_update:
        check_zip(portable)
    installer = build(version, stage, output, args.compiler)
    artifacts = {f.name: sha256(f) for f in (sources, third, portable, installer)}
    if args.web_demo:
        demonstration = output / f'Cadence-{version}-demo-web.zip'
        check_zip(args.web_demo)
        with zipfile.ZipFile(args.web_demo) as web:
            if 'index.html' not in web.namelist() or web.testzip() is not None:
                raise ValueError('Invalid web demonstration archive')
        if args.web_demo.resolve() != demonstration.resolve():
            shutil.copyfile(args.web_demo, demonstration)
        artifacts[demonstration.name] = sha256(demonstration)
    if args.sign_update:
        from sign_update import sign_package
        sign_package(portable, version, args.sign_update == 'preview', output)
        descriptor = output / f'Cadence-{version}-update.json'
        artifacts[descriptor.name] = sha256(descriptor)
    provenance = {'status': 'unsigned', 'version': version, 'source': identity,
                  'tools': evidence['tools'], 'dependency_manifest_sha256': sha256(SOURCE / 'packaging/third-party.lock.json'),
                  'verification_sha256': sha256(directory / 'verification.json'), 'audit': report, 'artifacts': artifacts}
    (output / f'Cadence-{version}-provenance.json').write_text(json.dumps(provenance, indent=2), encoding='utf-8')
    (output / f'Cadence-{version}-sha256.json').write_text(json.dumps(artifacts, indent=2), encoding='utf-8')
    if os.getenv('GITHUB_ACTIONS') == 'true':
        if output != (SOURCE / 'dist/unsigned').resolve():
            raise ValueError('Unexpected CI output directory')
        paths = ci_paths(output, version)
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.write(f'paths<<END\n{paths}\nEND\n')
    print(json.dumps({'version': version, 'status': 'unsigned', 'artifacts': artifacts}, indent=2))


if __name__ == '__main__':
    main()
