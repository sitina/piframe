import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('check_pi_dependencies',
                                            Path('scripts/check_pi_dependencies.py'))
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class TestPiDependencyCheck(unittest.TestCase):
    def setUp(self):
        self.artifact = {'version': '2.5.4', 'sha256': 'a' * 64,
                         'url': 'https://www.piwheels.org/simple/numpy/numpy-2.5.4-cp313-cp313-linux_armv6l.whl'}
        self.origin = {'url': self.artifact['url'],
                       'archive_info': {'hashes': {'sha256': self.artifact['sha256']}}}
        self.wheel = 'Wheel-Version: 1.0\nTag: cp313-cp313-linux_armv7l\n'

    def alias(self, **kwargs):
        dist = Mock(version='2.5.4')
        dist.read_text.side_effect = lambda name: {
            'direct_url.json': json.dumps(self.origin), 'WHEEL': self.wheel}[name]
        arguments = dict(name='numpy', version='2.5.4',
                         artifacts={'numpy': self.artifact},
                         supported={'cp313-cp313-linux_armv6l'},
                         distribution=Mock(return_value=dist))
        arguments.update(kwargs)
        return checker.reviewed_alias(**arguments)

    def test_exact_reviewed_alias_accepted(self):
        self.assertTrue(self.alias())

    def test_wrong_version_url_or_hash_refused(self):
        self.assertFalse(self.alias(version='2.5.3'))
        self.origin['url'] = 'https://example.org/unreviewed.whl'
        self.assertFalse(self.alias())
        self.origin['url'] = self.artifact['url']
        self.origin['archive_info']['hashes']['sha256'] = 'b' * 64
        self.assertFalse(self.alias())

    def test_other_platform_and_abi_refused(self):
        self.assertFalse(self.alias(supported={'cp313-cp313-linux_aarch64'}))
        self.wheel = 'Tag: cp311-cp311-linux_armv7l\n'
        self.assertFalse(self.alias())
        self.wheel = 'Tag: cp313-cp313-linux_aarch64\n'
        self.assertFalse(self.alias())

    def test_missing_or_mixed_tags_refused(self):
        self.wheel = 'Wheel-Version: 1.0\n'
        self.assertFalse(self.alias())
        self.wheel = 'Tag: cp313-cp313-linux_armv7l\nTag: cp311-cp311-linux_armv7l\n'
        self.assertFalse(self.alias())

    def test_unlisted_artifact_refused(self):
        self.assertFalse(self.alias(artifacts={}))

    def test_pip_errors_are_not_hidden(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest = Path(folder) / 'manifest.json'
            manifest.write_text(json.dumps({'artifacts': {'numpy': self.artifact}}))
            for code, output, alias_ok, succeeds in [
                (0, 'No broken requirements found.\n', False, True),
                (1, 'numpy 2.5.4 is not supported on this platform\n', True, True),
                (1, 'numpy 2.5.4 is not supported on this platform\n', False, False),
                (1, 'numpy 2.5.4 is not supported on this platform\nother requires missing\n', True, False),
                (2, 'unexpected error\n', True, False),
                (1, '', True, False),
            ]:
                with self.subTest(output=output, code=code, alias_ok=alias_ok), \
                        patch.object(checker.subprocess, 'run', return_value=
                                     subprocess.CompletedProcess([], code, output, '')), \
                        patch.object(checker, 'reviewed_alias', return_value=alias_ok), \
                        patch('builtins.print'):
                    if succeeds:
                        checker.check(manifest)
                    else:
                        with self.assertRaises(RuntimeError):
                            checker.check(manifest)


if __name__ == '__main__':
    unittest.main()
