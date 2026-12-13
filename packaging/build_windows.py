# SPDX-License-Identifier: GPL-3.0-only
import argparse
from collections import Counter
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from build_inputs import SOURCE, sha256, source_identity
from fetch_ffmpeg import EXECUTABLE_SHA256
from generate_fixture import generate


def compiler_environment(msvc, qt, lock):
    env = os.environ.copy()
    vc = msvc / 'VC/Tools/MSVC' / lock['msvc']
    sdk = msvc / 'Windows Kits/10'
    if not sdk.is_dir():
        sdk = Path(os.environ.get('WindowsSdkDir', 'C:/Program Files (x86)/Windows Kits/10'))
    sdk_version = lock['windows_sdk']
    required = [vc / 'bin/Hostx64/x64/cl.exe', sdk / 'Lib' / sdk_version / 'um/x64/kernel32.lib', qt / 'lib/cmake/Qt6/Qt6Config.cmake']
    for path in required:
        if not path.is_file():
            raise FileNotFoundError(path)
    import cmake
    binaries = [vc / 'bin/Hostx64/x64', sdk / 'bin' / sdk_version / 'x64', Path(sys.executable).parent, Path(cmake.CMAKE_BIN_DIR)]
    env['PATH'] = os.pathsep.join(map(str, binaries)) + os.pathsep + env['PATH']
    env['INCLUDE'] = os.pathsep.join(map(str, [vc / 'include', *[sdk / 'Include' / sdk_version / name for name in ('ucrt', 'shared', 'um', 'winrt')]]))
    env['LIB'] = os.pathsep.join(map(str, [vc / 'lib/x64', sdk / 'Lib' / sdk_version / 'ucrt/x64', sdk / 'Lib' / sdk_version / 'um/x64']))
    env['CMAKE_PREFIX_PATH'] = str(qt)
    return env, required[0]


def run(command, log, env, timeout=1800):
    print(log.name, flush=True)
    command = list(map(str, command))
    command[0] = shutil.which(command[0], path=env['PATH']) or command[0]
    with log.open('w', encoding='utf-8') as stream:
        result = subprocess.run(command, cwd=SOURCE, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError(f'{log.name}: exit {result.returncode}. Review the local build log.')


# Qt's floating docks require the native windowing plugin and a fresh QApplication.
NATIVE_TESTS = {
    'tests/test_studio200.py::test_compact_read_headers_preserve_tools_and_timeline',
    'tests/test_cadence.py::test_movable_panels_and_unified_open',
    'tests/test_studio200.py::test_edit_controls_and_inspector_toggles[floating]',
    'tests/test_studio200.py::test_video_layout_applies_only_settled_sizes',
}


def test_groups(nodes):
    if len(nodes) > 1 and NATIVE_TESTS.intersection(nodes):
        middle = len(nodes) // 2
        yield from test_groups(nodes[:middle])
        yield from test_groups(nodes[middle:])
    else:
        yield nodes


def case_id(node):
    from _pytest.junitxml import bin_xml_escape, mangle_test_address
    parts = mangle_test_address(node)
    return '.'.join(parts[:-1]), bin_xml_escape(parts[-1])


def run_tests(modules, directory, env):
    pytest = [sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider']
    collection = directory / 'collection.log'
    run([*pytest, '-q', '--collect-only', *modules], collection, env, 180)
    lines = collection.read_text(encoding='utf-8').splitlines()
    nodes = [line.rstrip() for line in lines if '::' in line and line.partition('::')[0] in modules]
    if (not nodes or len(set(nodes)) != len(nodes) or len(set(modules)) != len(modules)
            or {node.partition('::')[0] for node in nodes} != set(modules)
            or not any(re.fullmatch(rf'{len(nodes)} tests? collected in .+', line) for line in lines)):
        raise ValueError('Incomplete or duplicate pytest collection')

    groups = []
    for module in modules:
        selected = [node for node in nodes if node.partition('::')[0] == module]
        size = 1 if module == 'tests/test_studio200.py' else 8
        for pos in range(0, len(selected), size):
            groups.extend(test_groups(selected[pos:pos + size]))
    suites = ET.Element('testsuites')
    seen = Counter()
    print(f'{len(nodes)} tests in {len(groups)} isolated batches', flush=True)
    for index, group in enumerate(groups, 1):
        folder = directory / 'q' / str(index)
        folder.mkdir(parents=True)
        # The offscreen plugin can activate the floating toolbar instead of its test window.
        use_native = group[0] in NATIVE_TESTS or group[0].startswith('tests/test_scrub_bars220.py::')
        platform_name = 'windows' if use_native else 'offscreen'
        profile = dict(env, QT_QPA_PLATFORM=platform_name, CADENCE_DISABLE_UPDATES='1',
                       CADENCE_PREFS=str(folder / 'prefs.json'), CADENCE_CACHE=str(folder / 'cache'),
                       CADENCE_SYNC_ENDPOINT=str(folder / 'sync.json'), MAYA_APP_DIR=str(folder / 'maya'),
                       BLENDER_USER_SCRIPTS=str(folder / 'blender'), LOCALAPPDATA=str(folder),
                       APPDATA=str(folder), TEMP=str(folder), TMP=str(folder))
        log = folder / f'{index:03d}-{Path(group[0].partition("::")[0]).stem}.log'
        xml = folder / 'result.xml'
        try:
            run([*pytest, '-vv', *group, '--basetemp', folder / 't', '--junitxml', xml], log, profile, 360)
        except subprocess.TimeoutExpired:
            last = next((n for n in reversed(group) if n in log.read_text('utf-8', errors='replace')), group[0])
            raise RuntimeError(f'{log.name}: pytest timeout near {last}') from None
        suite, = ET.parse(xml).getroot().findall('testsuite')
        cases = suite.findall('testcase')
        actual = Counter((case.get('classname'), case.get('name')) for case in cases)
        if (any(int(suite.attrib[key]) for key in ('errors', 'failures', 'skipped'))
                or int(suite.attrib['tests']) != len(group) or actual != Counter(map(case_id, group))
                or any(case.find(tag) is not None for case in cases for tag in ('error', 'failure', 'skipped'))):
            raise ValueError(f'{log.name}: invalid pytest results')
        seen.update(actual)
        suites.append(suite)
    if seen != Counter(map(case_id, nodes)):
        raise ValueError('Incomplete or duplicate pytest results')
    ET.ElementTree(suites).write(directory / 'pytest.xml', encoding='utf-8', xml_declaration=True)
    print(f'All {len(nodes)} tests passed.', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--msvc-root', type=Path, required=True)
    parser.add_argument('--qt-root', type=Path, required=True)
    parser.add_argument('--build-dir', type=Path, default=SOURCE / '.build')
    args = parser.parse_args()
    lock = json.loads((SOURCE / 'packaging/toolchain.lock.json').read_text(encoding='utf-8'))
    if platform.python_version() != lock['python'] or platform.machine().lower() not in ('amd64', 'x86_64'):
        raise ValueError('Build requires pinned Python x64 version')
    packages = {}
    for line in (SOURCE / 'requirements-build.lock').read_text(encoding='utf-8').splitlines():
        requirement = line.split(' --hash=', 1)[0]
        if ' @ ' in requirement:
            from packaging.utils import parse_wheel_filename
            name, url = requirement.split(' @ ', 1)
            version = str(parse_wheel_filename(url.rsplit('/', 1)[1])[1])
        else:
            name, version = requirement.split('==')
        actual = importlib.metadata.version(name)
        if actual != version:
            raise ValueError(f'Package mismatch: {name}: expected {version}, found {actual}')
        packages[name] = actual
    directory = args.build_dir.resolve()
    if directory.exists():
        raise FileExistsError('Use a fresh build directory; validation never reuses old reports.')
    directory.mkdir(parents=True)
    (directory / 'temp').mkdir()
    identity = source_identity()
    env, compiler = compiler_environment(args.msvc_root.resolve(), args.qt_root.resolve(), lock)
    env.update(QT_QPA_PLATFORM='offscreen', CADENCE_RENDERER='software',
               CADENCE_CACHE=str(directory / 'cache'), CADENCE_PREFS=str(directory / 'preferences.json'),
               CADENCE_LANGUAGE='fr', PYTHONUTF8='1', TEMP=str(directory / 'temp'), TMP=str(directory / 'temp'))
    if sha256(SOURCE / 'vendor/ffmpeg.exe') != EXECUTABLE_SHA256:
        raise ValueError('Unexpected FFmpeg')
    generate(SOURCE / 'assets/Demonstration.mp4')
    run(['cmake', '-S', SOURCE / 'native', '-B', directory / 'native', '-G', 'Ninja',
         '-DCMAKE_BUILD_TYPE=Release', '-DCMAKE_TRY_COMPILE_CONFIGURATION=Release', '-DCMAKE_CXX_COMPILER=cl',
         '-DCMAKE_EXE_LINKER_FLAGS=/MANIFEST:NO', '-DCMAKE_SHARED_LINKER_FLAGS=/MANIFEST:NO'], directory / 'cmake-configure.log', env)
    run(['cmake', '--build', directory / 'native', '--parallel', '2'], directory / 'cmake-build.log', env)
    tests = json.loads((SOURCE / 'packaging/headless-tests.json').read_text(encoding='utf-8'))
    run_tests(tests, directory, env)
    run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', directory / 'dist', '--workpath', directory / 'pyinstaller', SOURCE / 'Cadence.spec'], directory / 'pyinstaller.log', env)
    payload = directory / 'dist/Cadence'
    smoke = {}
    for language in ('fr', 'en'):
        smoke_env = dict(env, CADENCE_LANGUAGE=language, CADENCE_SMOKE_MEDIA=str(SOURCE / 'assets/Demonstration.mp4'))
        run([payload / 'Cadence.exe', '--self-test', directory / f'smoke-{language}'], directory / f'smoke-{language}.log', smoke_env, 420)
        result_file = directory / f'smoke-{language}/result.json'
        result = json.loads(result_file.read_text(encoding='utf-8'))
        if result.get('status') != 'passed' or not result.get('frozen') or result.get('language') != language:
            raise ValueError(f'Invalid smoke test: {language}')
        smoke[language] = sha256(result_file)
    if source_identity()['source_sha256'] != identity['source_sha256']:
        raise ValueError('Source files changed during build')
    version = re.search(r"^VERSION\s*=\s*['\"]([^'\"]+)", (SOURCE / 'app.py').read_text(encoding='utf-8'), re.M)[1]
    tools = {'python': platform.python_version(), 'python_exe_sha256': sha256(sys.executable), 'packages': packages,
             'msvc': lock['msvc'], 'compiler_sha256': sha256(compiler), 'windows_sdk': lock['windows_sdk'], 'qt': lock['qt'],
             'qt_core_sha256': sha256(args.qt_root / 'bin/Qt6Core.dll'), 'ffmpeg_sha256': EXECUTABLE_SHA256}
    record = {'status': 'passed', 'version': version, 'source': identity, 'tools': tools, 'smoke': smoke,
              'pytest_xml_sha256': sha256(directory / 'pytest.xml'),
              'payload': {f.relative_to(payload).as_posix(): sha256(f) for f in sorted(payload.rglob('*')) if f.is_file()}}
    (directory / 'verification.json').write_text(json.dumps(record, indent=2), encoding='utf-8')
    print('Build and FR/EN verification passed.', flush=True)


if __name__ == '__main__':
    import msvcrt
    lock_path = SOURCE / '.deps/build.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as build_lock:
        if build_lock.tell() == 0:
            build_lock.write(b'0')
            build_lock.flush()
        build_lock.seek(0)
        msvcrt.locking(build_lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            main()
        finally:
            build_lock.seek(0)
            msvcrt.locking(build_lock.fileno(), msvcrt.LK_UNLCK, 1)
