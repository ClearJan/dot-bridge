"""Exercise snapshot transport against a temporary bare repository. No real auth."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dotbridge import repos
from dotbridge.common import BridgeError, run


NAME = 'alice/app'
URL = 'https://github.com/alice/app.git'


def git(root, *args):
    return run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', *args],
               cwd=root, env={'GIT_ALLOW_PROTOCOL': 'file'})


class Snapshots(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.source = self.work / 'source'
        self.source.mkdir()
        self.server = self.work / 'server.git'
        git(self.work, 'init', '--bare', '-q', '-b', 'trunk', str(self.server))
        self.info = {'private': True, 'full_name': NAME, 'default_branch': 'trunk',
                     'permissions': {'push': True}}
        self.created = []
        self.pushed = []
        for name in ('dotbridge.repos.api', 'dotbridge.common.api'):
            mock = patch(name, side_effect=self._api)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch('dotbridge.repos.run', side_effect=self._transport)
        mock.start()
        self.addCleanup(mock.stop)

    def _api(self, path, method='GET', data=None):
        if path == 'user':
            return {'login': 'Alice'}
        if path == 'user/repos' and method == 'POST':
            self.created.append(data)
            if data['auto_init']:
                self.seed()
            return self.info
        if path == 'repos/' + NAME:
            return self.info
        prefix = 'repos/' + NAME + '/git/ref/heads/'
        if path.startswith(prefix):
            sha = git(self.server, 'rev-parse', '--verify', 'refs/heads/' + path[len(prefix):])
            return {'object': {'sha': sha}}
        raise AssertionError('unexpected API call ' + path)

    def _transport(self, argv, **kwargs):
        self.assertEqual(argv[0], 'git')
        if 'push' in argv:
            self.pushed.append(argv)
        argv = [str(self.server) if arg == URL else arg for arg in argv]
        kwargs['env'] = {'GIT_ALLOW_PROTOCOL': 'file'}
        return run(argv, **kwargs)

    def seed(self):
        tmp = self.work / 'seed'
        git(self.work, 'init', '-q', '-b', 'trunk', str(tmp))
        (tmp / 'README.md').write_text('keep this')
        git(tmp, 'add', '.')
        git(tmp, 'commit', '-qm', 'baseline')
        git(tmp, 'push', str(self.server), 'trunk')
        return git(tmp, 'rev-parse', 'HEAD')

    def test_list_filters_permissions_visibility_and_paginates(self):
        pages = [[dict(self.info, full_name=f'alice/repo-{i}') for i in range(100)],
                 [dict(self.info, private=False), dict(self.info, visibility='internal'),
                  dict(self.info, permissions={'push': False}), dict(self.info, archived=True),
                  dict(self.info, full_name='team/collab', description='ok', updated_at='today')]]
        with patch.object(repos, 'api', side_effect=pages) as api:
            found = repos.list_repos()
        self.assertEqual(len(found), 101)
        self.assertEqual(found[-1], {'repo': 'team/collab', 'description': 'ok', 'updated': 'today'})
        self.assertIn('&page=2', api.call_args.args[0])

    def test_plain_import_uses_nested_ignore_filters_and_only_previewed_files(self):
        src = self.source
        (src / 'sub').mkdir()
        (src / 'sub/.gitignore').write_text('ignore.*\n')
        (src / 'sub/ignore.txt').write_text('skip')
        (src / 'sub/图 片.png').write_bytes(b'\x89PNG\x00')
        (src / 'task.py').write_text('pass\n')
        (src / 'task.py').chmod(0o755)
        (src / '.github/workflows').mkdir(parents=True)
        (src / '.github/workflows/deploy.yml').write_text('workflow')
        (src / '.env.local').write_text('do not publish')
        (src / 'config.toml').write_text('api_key = "a-sensitive-value"')
        (src / 'key.ini').write_text('-----BEGIN RSA ' + 'PRIVATE KEY-----')
        (src / 'info.json').write_text('{"api_' + 'key": "do-not-upload"}')
        (src / 'leak').write_text('ghp_' + 'x' * 36)
        (src / 'link').symlink_to(src / 'task.py')
        preview = repos.preview(str(src))
        expected = ['sub/.gitignore', 'sub/图 片.png', 'task.py']
        self.assertEqual(preview['files'], expected)
        self.assertEqual(preview['count'], 3)
        self.assertEqual(preview['bytes'], sum((src / f).stat().st_size for f in expected))
        self.assertIn('.env.local', preview['skipped'])
        self.assertNotIn('a-sensitive-value', str(preview))
        result = repos.prepare(NAME, create=True, folder=str(src), expected_digest=preview['digest'])
        self.assertEqual(result['base'], 'trunk')
        self.assertEqual(self.created, [{'private': True, 'name': 'app', 'auto_init': False}])
        got = git(self.server, 'ls-tree', '-r', '-z', '--name-only', result['sha'])
        self.assertEqual(sorted(got.rstrip('\0').split('\0')), expected)
        self.assertTrue(git(self.server, 'ls-tree', 'trunk', 'task.py').startswith('100755'))
        self.assertFalse((src / '.git').exists())

    def test_no_mutation_when_preview_changed(self):
        src = self.source
        file = src / 'task.py'
        file.write_text('old')
        before = repos.preview(str(src))['digest']
        file.write_text('new')
        with self.assertRaisesRegex(BridgeError, '重新预览'):
            repos.prepare(NAME, create=True, folder=str(src), expected_digest=before)
        self.assertFalse(self.created or self.pushed)
        file.write_text('old')
        file.chmod(0o755)
        self.assertNotEqual(repos.preview(str(src))['digest'], before)

    def test_auth_code_is_not_treated_as_a_credential(self):
        src = self.source
        (src / 'auth').mkdir()
        (src / 'auth/token.py').write_text('token = secrets.token_urlsafe(24)')
        (src / 'auth.py').write_text('import secrets')
        (src / '.github/actions').mkdir(parents=True)
        (src / '.github/actions/action.yml').write_text('action')
        (src / 'auth.json').write_text('{}')
        (src / '.aws').mkdir()
        (src / '.aws/config').write_text('private')
        self.assertEqual(repos.preview(str(src))['files'], ['auth.py', 'auth/token.py'])
        with self.assertRaises(BridgeError):
            repos.preview(str(src / '.aws'))

    def test_snapshot_never_writes_default_or_mutates_source_or_exports_history(self):
        original = self.seed()
        src = self.source
        git(src, 'init', '-q')
        git(src, 'remote', 'add', 'origin', 'git@github.com:Alice/app.git')
        (src / 'demo.txt').write_text('do not publish old history')
        (src / 'secret.pem').write_text('secret')
        git(src, 'add', '.')
        git(src, 'commit', '-qm', 'local only')
        (src / 'demo.txt').write_text('staged')
        git(src, 'add', 'demo.txt')
        (src / 'demo.txt').write_text('current file')
        (src / 'another.py').write_text('pass')
        original_index = (src / '.git/index').read_bytes()
        head = git(src, 'rev-parse', 'HEAD')
        ret = repos.prepare(NAME, folder=str(src), include_changes=True)
        self.assertTrue(ret['base'].startswith('dot/input-'))
        self.assertEqual(ret['default_branch'], 'trunk')
        self.assertEqual(original, git(self.server, 'rev-parse', 'trunk'))
        self.assertEqual(original, git(self.server, 'rev-parse', ret['sha'] + '^'))
        self.assertEqual(git(self.server, 'show', ret['sha'] + ':README.md'), 'keep this')
        self.assertEqual(git(self.server, 'show', ret['sha'] + ':demo.txt'), 'current file')
        self.assertNotIn('secret.pem', git(self.server, 'ls-tree', '-r', ret['sha']))
        self.assertEqual(git(self.server, 'rev-list', '--all', '--count'), '2')
        self.assertEqual(head, git(src, 'rev-parse', 'HEAD'))
        self.assertEqual(original_index, (src / '.git/index').read_bytes())

    def test_unchanged_source_reuses_base(self):
        initial = self.seed()
        git(self.source, 'init', '-q')
        git(self.source, 'remote', 'add', 'origin', URL)
        (self.source / 'README.md').write_text('keep this')
        result = repos.prepare(NAME, folder=str(self.source), include_changes=True)
        self.assertEqual((result['base'], result['sha']), ('trunk', initial))
        self.assertFalse(self.pushed)

    def test_remote_selection_does_not_read_source_or_push(self):
        initial = self.seed()
        ret = repos.prepare(NAME, folder='/no/local/repo')
        self.assertEqual(ret['sha'], initial)
        self.assertFalse(self.created or self.pushed)

    def test_protect_against_wrong_target(self):
        with self.assertRaises(BridgeError):
            repos.prepare('bob/app', create=True)
        with self.assertRaises(BridgeError):
            repos.prepare(NAME, include_changes=True)
        with self.assertRaises(BridgeError):
            repos.prepare(NAME, include_changes=True, folder=str(self.source))
        git(self.source, 'init', '-q')
        git(self.source, 'remote', 'add', 'origin', URL + '.other')
        with self.assertRaises(BridgeError):
            repos.prepare(NAME, include_changes=True, folder=str(self.source))
        self.info['private'] = False
        with self.assertRaises(BridgeError):
            repos.prepare(NAME)
        self.assertFalse(self.created or self.pushed)

    def test_initialize_without_source(self):
        result = repos.prepare(NAME, create=True)
        self.assertEqual(self.created, [{'name': 'app', 'private': True, 'auto_init': True}])
        self.assertEqual(git(self.server, 'rev-parse', 'trunk'), result['sha'])
        self.assertTrue(result['created'])
        self.assertFalse(self.pushed)

    def test_changed_visibility_stops_push(self):
        (self.source / 'a.txt').write_text('hello')
        with patch.object(repos, 'private_repo', side_effect=[
                self.info, BridgeError('visibility changed')]):
            with self.assertRaisesRegex(BridgeError, 'visibility changed'):
                repos.prepare(NAME, create=True, folder=str(self.source))
        self.assertFalse(self.pushed)

    def test_ref_propagation_retries_only_read(self):
        head = 'a' * 40
        with patch.object(repos, 'api', side_effect=[
                BridgeError('HTTP 409'), {'object': {'sha': head}}]) as api, \
                patch.object(repos.time, 'sleep'):
            self.assertEqual(repos._head(NAME, 'trunk', fresh=True), head)
            self.assertEqual(api.call_count, 2)
            self.assertEqual(api.call_args_list[0], api.call_args_list[1])


if __name__ == '__main__':
    unittest.main()
