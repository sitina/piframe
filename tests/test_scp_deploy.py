"""Exercise overwrite decisions against real files without contacting a Pi."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('deploy_scp', Path('scripts/deploy_scp.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class TestScpDeploy(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.stage = self.root / 'stage'
        self.payload = self.stage / 'payload'
        self.payload.mkdir(parents=True)
        self.destination = self.root / 'remote application'
        self.destination.mkdir()

    def install(self, answers=''):
        return subprocess.run(
            [sys.executable, '-c', deploy.INSTALLER, str(self.stage), str(self.destination)],
            input=answers, capture_output=True, text=True)

    def test_new_files_copied_and_unrelated_state_preserved(self):
        (self.payload / 'app.py').write_text('new code')
        (self.destination / 'token.pickle').write_bytes(b'private')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.destination / 'app.py').read_text(), 'new code')
        self.assertEqual((self.destination / 'token.pickle').read_bytes(), b'private')

    def test_confirm_decline_and_default_no(self):
        for answer, expected in [('yes\n', 'new'), ('n\n', 'old'), ('\n', 'old')]:
            with self.subTest(answer=answer):
                (self.payload / 'app.py').write_text('new')
                (self.destination / 'app.py').write_text('old')
                result = self.install(answer)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('Overwrite ', result.stdout)
                self.assertEqual((self.destination / 'app.py').read_text(), expected)

    def test_identical_files_do_not_prompt(self):
        for folder in [self.payload, self.destination]:
            (folder / 'app.py').write_text('same')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('1 unchanged', result.stdout)
        self.assertNotIn('Overwrite ', result.stdout)

    def test_remote_symlink_parent_cannot_redirect_writes(self):
        outside = self.root / 'private'
        outside.mkdir()
        (outside / 'settings.py').write_text('private')
        (self.destination / 'config').symlink_to(outside, target_is_directory=True)
        (self.payload / 'config').mkdir()
        (self.payload / 'config/settings.py').write_text('incoming')
        result = self.install('yes\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Refusing remote symlink', result.stderr)
        self.assertEqual((outside / 'settings.py').read_text(), 'private')

    def test_interrupted_prompt_preserves_existing_file(self):
        (self.payload / 'app.py').write_text('new')
        (self.destination / 'app.py').write_text('old')
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual((self.destination / 'app.py').read_text(), 'old')

    def test_only_tracked_working_tree_files_staged(self):
        repo = self.root / 'repo'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / 'app.py').write_text('original')
        (repo / 'deleted.py').write_text('deleted')
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        (repo / 'app.py').write_text('local edits')
        (repo / 'deleted.py').unlink()
        (repo / 'token.pickle').write_bytes(b'private')
        (repo / 'AGENTS.md').symlink_to(self.root / 'shared-instructions')
        subprocess.run(['git', '-C', str(repo), 'add', 'AGENTS.md'], check=True)
        self.assertEqual(deploy.stage_files(repo, self.payload), 1)
        self.assertFalse((self.payload / 'AGENTS.md').is_symlink())
        self.assertEqual((self.payload / 'app.py').read_text(), 'local edits')
        self.assertFalse((self.payload / 'token.pickle').exists())
        self.assertFalse((self.payload / 'deleted.py').exists())

    def test_tracked_symlink_is_rejected(self):
        repo = self.root / 'repo'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / 'secret').symlink_to(self.root / 'outside')
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        with self.assertRaisesRegex(RuntimeError, 'Refusing local symlink'):
            deploy.stage_files(repo, self.payload)

    def test_transport_uses_configured_target_and_cleans_up_after_scp_failure(self):
        for fail_copy in (False, True):
            with self.subTest(fail_copy=fail_copy):
                calls = []

                def run(command, **kwargs):
                    calls.append(command)
                    if command[0] == 'scp' and fail_copy:
                        raise subprocess.CalledProcessError(1, command)
                    return subprocess.CompletedProcess(
                        command, 0, stdout='/tmp/piframe-upload.ABC123\n')

                arguments = ['deploy_scp.py', '--host', 'pi.example', '--user', 'alice',
                             '--port', '2222', '--destination', '/home/alice/photo frame']
                with patch.object(sys, 'argv', arguments), \
                        patch.object(sys.stdin, 'isatty', return_value=True), \
                        patch.object(deploy, 'stage_files', return_value=1), \
                        patch.object(deploy.subprocess, 'run', side_effect=run), \
                        patch('builtins.print'):
                    if fail_copy:
                        with self.assertRaises(subprocess.CalledProcessError):
                            deploy.main()
                    else:
                        deploy.main()
                scp = next(command for command in calls if command[0] == 'scp')
                self.assertEqual(scp[scp.index('-P') + 1], '2222')
                self.assertEqual(scp[-1], 'alice@pi.example:/tmp/piframe-upload.ABC123/')
                self.assertFalse(any('PubkeyAuthentication' in part or
                                     'PreferredAuthentications' in part for part in calls[0]))
                self.assertEqual(calls[0][-1], 'alice@pi.example')
                self.assertEqual(calls[-1][-3:], ['-O', 'exit', 'alice@pi.example'])
                self.assertTrue(any('shutil.rmtree' in command[-1] for command in calls))
                installer_calls = [command for command in calls if '-t' in command]
                self.assertEqual(len(installer_calls), 0 if fail_copy else 1)
                if installer_calls:
                    self.assertIn("'/home/alice/photo frame'", installer_calls[0][-1])


if __name__ == '__main__':
    unittest.main()
