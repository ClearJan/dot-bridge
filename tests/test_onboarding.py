"""Offline first-run tests with isolated data, simulated CLI tools and no network."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

import os
import subprocess
import shutil as real_shutil

from dotbridge import cli, tasks
from dotbridge.common import BridgeError


class Setup(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        for context in (
            patch.multiple(tasks, DATA=self.home/'data', PROFILE=self.home/'data/profile.json',
                           TASKS=self.home/'data/tasks'),
            patch.object(Path, 'cwd', return_value=self.home),
            patch.object(cli.shutil, 'which', side_effect=lambda tool: '/fake/' + tool),
        ):
            context.start()
            self.addCleanup(context.stop)
        runner = patch.object(tasks, 'run', return_value='Example')
        self.run = runner.start()
        self.addCleanup(runner.stop)
        self.url = 'https://chatgpt.com/dots/user-001~one'

    def invoke(self, *args, stdin='', ok=True):
        output, error = io.StringIO(), io.StringIO()
        with patch('sys.argv', ['dot-bridge', *args]), patch('sys.stdin', io.StringIO(stdin)), \
                redirect_stdout(output), redirect_stderr(error):
            code = cli.main()
        if not ok:
            self.assertEqual(code, 1)
            self.assertFalse(output.getvalue())
            return error.getvalue()
        self.assertEqual(code, 0, error.getvalue())
        self.assertFalse(error.getvalue())
        return output.getvalue().strip()

    def doctor(self):
        raw = self.invoke('doctor')
        self.assertNotIn(self.url, raw)
        self.assertNotIn('dot_url', raw)
        return json.loads(raw)

    def test_missing_cli_never_creates_data_or_runs_gh(self):
        with patch.object(cli.shutil, 'which', return_value=None):
            first = self.doctor()
        self.assertFalse(first['gh'])
        self.assertFalse(first['setup']['ready'])
        self.assertIn('GitHub CLI', first['setup']['github_error'])
        self.run.assert_not_called()
        self.assertFalse(tasks.DATA.exists())

    def test_missing_login_is_actionable_and_errors_are_private(self):
        self.run.side_effect = BridgeError(self.url + ' ghp_' + 's'*32)
        state = self.doctor()['setup']
        self.assertFalse(state['ready'])
        self.assertIn('gh auth login', state['github_error'])
        self.assertNotIn('ghp_', state['github_error'])
        self.assertEqual(state['dot_status'], 'unverified')
        self.run.assert_called_once()
        self.invoke('configure', '--dot-url', self.url, ok=False)
        self.assertFalse(tasks.DATA.exists())

    def test_transient_login_lookup_retries_the_same_read_once(self):
        self.run.side_effect = [BridgeError('操作超时。'), 'Example']
        self.assertEqual(self.doctor()['login'], 'Example')
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args_list[0], self.run.call_args_list[1])
        self.assertEqual(self.run.call_args.args[0][-3:], ['user', '--jq', '.login'])
        self.assertFalse(tasks.DATA.exists())

    def test_repeated_network_failure_does_not_suggest_reauthentication(self):
        self.run.side_effect = BridgeError('HTTP 503 ' + self.url)
        message = self.doctor()['setup']['github_error']
        self.assertIn('联网', message)
        self.assertNotIn('gh auth login', message)
        self.assertEqual(self.run.call_count, 2)
        self.assertFalse(tasks.DATA.exists())

    def test_remote_first_run_and_rebind_maintain_channel(self):
        first = self.doctor()
        self.assertFalse(first['setup']['ready'])
        self.assertEqual(first['login'], 'Example')
        self.assertEqual(first['setup']['dot_status'], 'missing')
        self.assertIn('configure', first['setup']['next_step'])
        self.assertIn('python', first)
        self.assertEqual(self.run.call_count, 1)
        self.assertLessEqual(self.run.call_args.kwargs['timeout'], 10)
        self.assertFalse(tasks.DATA.exists())
        result = self.invoke('configure', stdin=self.url+'/?ref=abc#secret\n')
        self.assertEqual(json.loads(result), dict(login='Example', dot_configured=True))
        old = tasks.profile()
        self.assertEqual(old['dot_url'], self.url)
        self.assertEqual(self.invoke('destination'), self.url)
        with patch.object(cli, 'git_path', return_value=None):
            state = self.doctor()['setup']
            self.assertTrue(state['ready'])
            self.assertFalse(state['git'])
            self.assertEqual(state['dot_status'], 'configured')
        self.invoke('configure', '--dot-url', self.url+'2')
        self.assertEqual(tasks.profile(), dict(old, dot_url=self.url+'2'))

    def test_invalid_stored_address_distinct_from_legacy_placeholder(self):
        self.invoke('configure', '--dot-url', self.url)
        old = tasks.profile()
        for address, status in [(tasks.DOT, 'missing'), ('https://example.org', 'invalid')]:
            tasks.save(tasks.PROFILE, dict(old, dot_url=address))
            before = tasks.PROFILE.read_bytes()
            state = self.doctor()['setup']
            self.assertEqual(state['dot_status'], status)
            self.assertFalse(state['ready'])
            self.invoke('destination', ok=False)
            self.assertEqual(tasks.PROFILE.read_bytes(), before)

    def test_wrong_or_ambiguous_destination_does_not_replace_binding(self):
        self.invoke('configure', '--dot-url', self.url)
        before = tasks.PROFILE.read_bytes()
        self.run.reset_mock()
        for url in (tasks.DOT, tasks.DOT+'/', 'https://chatgpt.com/c/example', tasks.DOT+'/new',
                    self.url+'/other', self.url+'%2fsecret', self.url.replace('https:', 'http:'),
                    'https://evil.test@chatgpt.com/dots/wrong', 'https://chatgpt.com.evil.test/dots/wrong',
                    'https://chatgpt.com/dots/test\nabc', 'https://[bad/', self.url+'\\x', ''):
            with self.subTest(url=url):
                self.invoke('configure', stdin=url, ok=False)
        self.run.assert_not_called()
        self.assertEqual(tasks.PROFILE.read_bytes(), before)

    def test_no_binding_no_remote_or_local_writes(self):
        with patch.object(tasks.repos, 'prepare') as create, self.assertRaises(BridgeError):
            tasks.send(repo='demo', create=True, prompt='write tests')
        create.assert_not_called()
        self.invoke('destination', ok=False)
        self.assertEqual(self.invoke('list'), '[]')
        self.assertFalse(tasks.DATA.exists())

    def test_account_changed_cannot_access_or_overwrite_existing_binding(self):
        self.invoke('configure', '--dot-url', self.url)
        old = tasks.PROFILE.read_bytes()
        self.run.return_value = 'Another'
        state = self.doctor()
        self.assertFalse(state['setup']['ready'])
        self.assertIn('gh auth switch', state['setup']['github_error'])
        self.invoke('destination', ok=False)
        self.invoke('configure', '--dot-url', self.url+'2', ok=False)
        self.assertEqual(tasks.PROFILE.read_bytes(), old)

    def test_local_origin_does_not_leak_credentials(self):
        (self.home/'.git').mkdir()
        self.run.side_effect = ['git@github.com:Example/test.git', 'Example',
                                'https://secret@github.com/Example/test.git', 'Example']
        self.assertEqual(self.doctor()['repo'], 'Example/test')
        self.assertEqual(self.doctor()['repo'], '')


    def test_sandbox_denial_is_not_reported_as_a_login_problem(self):
        self.run.side_effect = BridgeError(
            'failed to read configuration: open /Users/x/.config/gh/config.yml: operation not permitted')
        message = self.doctor()['setup']['github_error']
        self.assertIn('沙箱', message)
        self.assertNotIn('gh auth login', message)
        self.assertEqual(self.run.call_count, 1)


class Diagnostics(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def install(self, client, manifest):
        root = self.home / cli.INSTALLS[client]
        root.mkdir(parents=True)
        (root / cli.MANIFEST).write_text(json.dumps(manifest))
        return root

    def test_install_check_compares_both_clients(self):
        mine = self.install('antigravity', {'SKILL.md': 'a'})
        with patch.object(Path, 'home', return_value=self.home), patch.object(cli, 'INSTALL_ROOT', mine):
            self.assertEqual(cli.install_check()['peer_status'], 'missing')
            self.install('codex', {'SKILL.md': 'a'})
            self.assertEqual(cli.install_check(), dict(client='antigravity', peer='codex', peer_status='same'))
            (self.home / cli.INSTALLS['codex'] / cli.MANIFEST).write_text('{"SKILL.md": "b"}')
            self.assertEqual(cli.install_check()['peer_status'], 'mismatch')
        with patch.object(cli, 'INSTALL_ROOT', self.home / 'checkout'):
            self.assertEqual(cli.install_check()['peer_status'], 'not_applicable')

    def test_proxy_hint_only_when_proxy_lives_in_global_git_config(self):
        git = real_shutil.which('git')
        if not git:
            self.skipTest('git needed')
        env = dict(HOME=str(self.home), PATH=os.environ.get('PATH', ''), GIT_CONFIG_NOSYSTEM='1')
        with patch.dict(os.environ, env, clear=True), patch.object(cli, 'git_path', return_value=git):
            self.assertEqual(cli.proxy_check(), '')
            (self.home / '.gitconfig').write_text('[http]\n\tproxy = http://127.0.0.1:7890\n')
            self.assertIn('HTTPS_PROXY', cli.proxy_check())
            with patch.dict(os.environ, HTTPS_PROXY='http://127.0.0.1:7890'):
                self.assertEqual(cli.proxy_check(), '')
        with patch.object(cli, 'git_path', return_value=None):
            self.assertEqual(cli.proxy_check(), '')
