# SPDX-License-Identifier: GPL-3.0-only
"""Regression tests with fake, runtime-generated values only."""
from pathlib import Path
from io import BytesIO
import sys
import unittest
from zipfile import ZipFile, ZipInfo
sys.path.insert(0,str(Path(__file__).resolve().parent))
from release_privacy import BLOCK, check_name, check_stream, check_zip


def zipped(name, data):
    result = BytesIO()
    with ZipFile(result, 'w') as z:
        z.writestr(name, data)
    return result


class ReleasePrivacyTests(unittest.TestCase):
    def test_artifact_names(self):
        for name in ('.env', 'nested/.env.local', 'tmp/id_ed25519', 'key.pfx', 'auth.p12',
                     'secret.key', 'x/credentials.json', '.git/config', 'log.dmp', '../config'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_name(name)

    def test_profile_paths(self):
        for root in ('C:' + '/Us'+'ers/', '/ho'+'me/', '/Us'+'ers/'):
            value = root + 'synthetic_person' + '/src/lib.pdb'
            for path in (value, value.replace('/', '\\'), value.replace('/', '\\\\')):
                for encoding in ('utf8', 'utf-16le', 'utf-16be'):
                    with self.subTest(encoding=encoding,root=root), self.assertRaises(ValueError):
                        check_stream(BytesIO(b'x'*(BLOCK-4)+path.encode(encoding)), 'app.dll')

    def test_secret_signatures(self):
        values = ['gh'+'p_'+'A'*36, 'AK'+'IA'+'A'*16, 'sk'+'-proj-'+'x'*40,
                  '-----BEGIN '+'PRIVATE KEY-----\n'+'A'*32, 'api_key'+'="unknown'+'9'*20+'"',
                  'https:'+'//user:abc'+'def0123@example.invalid/test']
        for value in values:
            for encoding in ('utf8','utf-16le'):
                with self.assertRaises(ValueError) as caught:
                    check_stream(BytesIO(value.encode(encoding)), 'redaction.txt')
                self.assertNotIn(value, str(caught.exception))

    def test_nested_source_zip(self):
        inner = zipped('cadence/file.py', b'gh'+b'p_'+b'A'*36)
        with self.assertRaises(ValueError):
            check_zip(zipped('Cadence/Licences/Cadence-sources.zip', inner.getvalue()))
        with self.assertRaises(ValueError):
            check_zip(zipped('Cadence-sources.zip', inner.getvalue()))

    def test_ambiguous_names(self):
        for value in ('app/./file', 'app//file', 'app/name. ', 'app/CON.txt', 'app\\name', 'app/.git.'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                check_name(value)
        package = BytesIO()
        with ZipFile(package, 'w') as archive:
            archive.writestr('folder/a', 'first')
            archive.writestr('folder/A', 'second')
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            check_zip(package)

    def test_reject_directory_links_and_unexpected_recursion(self):
        link = ZipInfo('data/')
        link.external_attr = 0o120777 << 16
        with self.assertRaisesRegex(ValueError, 'Linked'):
            check_zip(zipped(link, b''))
        item = zipped('cadence/file.py', b'pass')
        inner = zipped('Cadence-sources.zip', item.getvalue())
        with self.assertRaisesRegex(ValueError, 'Unexpected source'):
            check_zip(zipped('Cadence-sources.zip', inner.getvalue()))

    def test_safe_inputs(self):
        check_name('assets/update-key.txt')
        check_stream(BytesIO(b'-----BEGIN PUBLIC KEY-----\n'+b'A'*64), 'public.pem')
        check_stream(BytesIO(b'AS'+b'IA\0'+b'A'*16), 'symbols.dll')
        check_zip(zipped('Cadence/libssl-3-x64.dll', b'RSDS'+b'0'*20+b'libssl-3-x64.pdb'))


if __name__ == '__main__':
    unittest.main()
