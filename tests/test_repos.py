"""Exercise snapshot transport against a temporary bare repository. No real auth."""

from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from dotbridge import cli, repos, tasks
from dotbridge.common import BridgeError, run


NAME = 'alice/app'
URL = 'https://github.com/alice/app.git'


def git(root, *args):
    return run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', *args],
               cwd=root, env={'GIT_ALLOW_PROTOCOL': 'file'})


class Snapshots(unittest.TestCase):
    def test_dispatch_conflicts_neither_post_an_issue_nor_advance_local_state(self):
        """Run the CLI through its real local state and Git transport, faking only GitHub."""
        home = self.work / 'profile'
        branch = 'projects/web'
        issues = []

        def api(path, method='GET', data=None):
            if method == 'GET' and path.startswith('repos/' + NAME + '/issues?creator='):
                return issues.copy()
            self.assertEqual((path, method), ('repos/' + NAME + '/issues', 'POST'))
            issues.append(dict(data, number=len(issues) + 1, user={'login': 'Alice'}))
            return issues[-1]

        def invoke(*args):
            return cli.execute(cli.parser().parse_args(args))

        def dispatch(prompt, *flags):
            digest = invoke('preview', str(self.source))['digest']
            return invoke('dispatch', '--project', 'web', '--folder', str(self.source),
                          '--digest', digest, '--prompt', prompt, *flags)

        self.info['has_issues'] = True
        with patch.multiple(tasks, DATA=home, PROFILE=home/'profile.json', TASKS=home/'tasks',
                            account=lambda: 'Alice', api=api):
            tasks.configure('https://chatgpt.com/dots/demo', repo=NAME)
            for name in ('a.py', 'b.py'):
                (self.source / name).write_text('start')
            first = dispatch('Initial task')
            self.assertEqual(first['action'], 'notify_once')
            state = tasks._project_file('web')
            before = state.read_bytes()
            self.remote_edit(branch, 'src/keep.py', 'remote')
            (self.source / 'src').write_text('file')
            with self.assertRaisesRegex(BridgeError, '路径冲突'):
                dispatch('Next task')
            (self.source / 'src').unlink()
            self.remote_edit(branch, 'a.py', 'one')
            for name in ('a.py', 'b.py'):
                (self.source / name).write_text('local')

            def confirmation():
                with self.assertRaises(BridgeError) as error:
                    dispatch('Next task')
                return re.search(r'--conflict-token ([a-f0-9]{64})', str(error.exception)).group(1)

            token = confirmation()
            latest = self.remote_edit(branch, 'b.py', 'two')
            with self.assertRaisesRegex(BridgeError, '失效'):
                dispatch('Next task', '--overwrite-remote', '--conflict-token', token)
            self.assertEqual(git(self.server, 'rev-parse', branch), latest)
            self.assertEqual(state.read_bytes(), before)
            self.assertEqual(list(home.glob('*.pending')), [])
            self.assertEqual((len(issues), len(self.pushed)), (1, 1))
            second = dispatch('Next task', '--overwrite-remote', '--conflict-token', confirmation())
            self.assertEqual((len(issues), len(self.pushed)), (2, 2))
            task = tasks.get_task(second['id'])
            self.assertEqual(task['overwritten'], ['a.py', 'b.py'])
            self.assertEqual(task['sha'], tasks.load(state)['last_sync'])
            self.assertEqual(git(self.server, 'show', branch + ':src/keep.py'), 'remote')
            self.assertEqual(git(self.server, 'rev-parse', branch + '^'), latest)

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
        if path.startswith('repos/' + NAME + '/compare/'):
            base, head = path.split('/compare/')[1].split('?')[0].split('...')
            try:
                common = git(self.server, 'merge-base', base, head)
            except BridgeError:
                common = None
            return {'status': 'ahead' if common == base else 'diverged',
                    'merge_base_commit': {'sha': common}}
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

    def test_legacy_snapshot_also_blocks_directory_replacing_a_file(self):
        initial = self.seed()
        git(self.source, 'init', '-q')
        git(self.source, 'remote', 'add', 'origin', URL)
        (self.source / 'README.md').mkdir()
        (self.source / 'README.md/details').write_text('local')
        with self.assertRaisesRegex(BridgeError, '路径冲突'):
            repos.prepare(NAME, folder=str(self.source), include_changes=True)
        self.assertFalse(self.pushed)
        self.assertEqual(git(self.server, 'rev-parse', 'trunk'), initial)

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

    # ----- one orphan branch per project -------------------------------------------------

    def remote_edit(self, branch, name, content):
        tmp = self.work / ('edit-' + str(len(list(self.work.iterdir()))))
        git(self.work, 'clone', '-q', '-b', branch, str(self.server), str(tmp))
        (tmp / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp / name).write_text(content)
        git(tmp, 'add', '.')
        git(tmp, 'commit', '-qm', 'dot change')
        git(tmp, 'push', '-q', 'origin', branch)
        return git(tmp, 'rev-parse', 'HEAD')

    def sync(self, base=None, **options):
        digest = repos.preview(str(self.source))['digest']
        return repos.prepare_project(NAME, 'web', login='Alice', folder=str(self.source),
                                     expected_digest=digest, base_files=base, **options)

    def conflict(self, base, *paths):
        pushes = len(self.pushed)
        with self.assertRaises(BridgeError) as stopped:
            self.sync(base)
        self.assertEqual(len(self.pushed), pushes)
        message = str(stopped.exception)
        for path in paths:
            self.assertIn(path, message)
        token = re.search(r'--overwrite-remote --conflict-token ([a-f0-9]{64})', message)
        self.assertIsNotNone(token, message)
        return token.group(1)

    def test_project_branch_is_orphan_and_isolated_from_default(self):
        initial = self.seed()
        (self.source / 'app.py').write_text('v1')
        first = self.sync()
        self.assertEqual(first['base'], 'projects/web')
        self.assertEqual(first['project'], 'web')
        self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), first['sha'])
        self.assertEqual(git(self.server, 'rev-list', '--count', first['sha']), '1')
        self.assertEqual(git(self.server, 'ls-tree', '-r', '--name-only', first['sha']), 'app.py')
        self.assertEqual(git(self.server, 'rev-parse', 'trunk'), initial)
        self.assertEqual(set(first['project_files']), {'app.py'})
        # Unchanged source reuses the branch without a push.
        pushes = len(self.pushed)
        self.assertEqual(self.sync(first['project_files'])['sha'], first['sha'])
        self.assertEqual(len(self.pushed), pushes)
        # Dispatch without a folder uses the existing branch.
        remote = repos.prepare_project(NAME, 'web', login='Alice')
        self.assertEqual((remote['base'], remote['sha'], remote['project_files']),
                         ('projects/web', first['sha'], None))

    def test_resync_keeps_merged_dot_changes_and_uploads_only_local_edits(self):
        (self.source / 'app.py').write_text('v1')
        (self.source / 'notes.txt').write_text('n1')
        first = self.sync()
        dot = self.remote_edit('projects/web', 'app.py', 'dot fixed')
        (self.source / 'notes.txt').write_text('n2')
        (self.source / 'new.txt').write_text('new')
        second = self.sync(first['project_files'])
        self.assertEqual(git(self.server, 'rev-parse', second['sha'] + '^'), dot)
        self.assertEqual(git(self.server, 'show', second['sha'] + ':app.py'), 'dot fixed')
        self.assertEqual(git(self.server, 'show', second['sha'] + ':notes.txt'), 'n2')
        self.assertEqual(git(self.server, 'show', second['sha'] + ':new.txt'), 'new')
        # The next sync still keeps Dot's version while the local copy is untouched.
        third = self.sync(second['project_files'])
        self.assertEqual(third['sha'], second['sha'])

    def test_both_sides_changed_is_a_conflict_unless_overwritten(self):
        (self.source / 'app.py').write_text('v1')
        first = self.sync()
        self.remote_edit('projects/web', 'app.py', 'dot fixed')
        (self.source / 'app.py').write_text('local edit')
        base = first['project_files']
        token = self.conflict(base, 'app.py')
        with self.assertRaises(BridgeError):
            self.sync(base, overwrite_remote=True)
        with self.assertRaises(BridgeError):
            self.sync(base, conflict_token=token)
        forced = self.sync(base, overwrite_remote=True, conflict_token=token)
        self.assertEqual(forced['overwritten'], ['app.py'])
        self.assertEqual(git(self.server, 'show', forced['sha'] + ':app.py'), 'local edit')

    def test_local_file_cannot_replace_remote_directory(self):
        (self.source / 'base').write_text('base')
        base = self.sync()['project_files']
        remote = self.remote_edit('projects/web', 'src/lib/main.py', 'dot')
        (self.source / 'src').write_text('file')
        self.assert_structural_conflict(base, remote)

    def test_local_directory_cannot_replace_remote_file(self):
        (self.source / 'base').write_text('base')
        base = self.sync()['project_files']
        remote = self.remote_edit('projects/web', 'src', 'dot')
        (self.source / 'src/lib').mkdir(parents=True)
        (self.source / 'src/lib/main.py').write_text('local')
        self.assert_structural_conflict(base, remote)

    def test_case_collisions_are_blocked_before_push(self):
        (self.source / 'base').write_text('base')
        base = self.sync()['project_files']
        cases = [('Readme.md', 'README.md'), ('App', 'app/main.py'),
                 ('Lib/a.py', 'lib/b.py'), ('Assets/icon', 'assets')]
        for remote_path, local_path in cases:
            with self.subTest(remote=remote_path, local=local_path):
                # Use a separate server-side path for each case. The two aliases
                # are never created together on the host filesystem.
                remote = self.remote_edit('projects/web', remote_path, 'remote')
                local = self.source / local_path
                local.parent.mkdir(parents=True, exist_ok=True)
                local.write_text('local')
                try:
                    self.assert_structural_conflict(base, remote)
                finally:
                    local.unlink()

    def test_unicode_equivalent_names_conflict_even_if_their_children_differ(self):
        # Build Git paths directly. macOS may normalize the two spellings on disk.
        for target in (['café', 'cafe\u0301'], ['café/a.txt', 'cafe\u0301/b.txt'],
                       ['Docs/Über.txt', 'docs/U\u0308BER.txt']):
            with self.subTest(paths=target), self.assertRaisesRegex(BridgeError, '路径冲突'):
                repos.check_portable_paths(target)
        repos.check_portable_paths(['café', 'café/中文 字.txt', 'café/README', 'other/Readme'])

    def assert_structural_conflict(self, base, remote):
        pushes = len(self.pushed)
        for options in ({}, dict(overwrite_remote=True, conflict_token='a' * 64)):
            with self.assertRaisesRegex(BridgeError, '路径冲突'):
                self.sync(base, **options)
        self.assertEqual(len(self.pushed), pushes)
        self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), remote)

    def test_remote_symlink_and_gitlink_are_preserved_and_never_overwritten(self):
        (self.source / 'base').write_text('base')
        first = self.sync()
        tmp = self.work / 'remote'
        git(self.work, 'clone', '-q', '-b', 'projects/web', str(self.server), str(tmp))
        (tmp / 'link').symlink_to('base')
        git(tmp, 'add', 'link')
        git(tmp, 'update-index', '--add', '--cacheinfo', '160000', first['sha'], 'submodule')
        git(tmp, 'commit', '-qm', 'link and gitlink')
        git(tmp, 'push', '-q', 'origin', 'projects/web')
        (self.source / 'other').write_text('unrelated')
        result = self.sync(first['project_files'])
        for name, mode in [('link', '120000'), ('submodule', '160000')]:
            with self.subTest(path=name):
                self.assertTrue(git(self.server, 'ls-tree', result['sha'], name).startswith(mode))
                (self.source / name).write_text('local')
                self.assert_structural_conflict(result['project_files'], result['sha'])
                (self.source / name).unlink()

    def test_approved_conflict_does_not_cover_a_later_remote_edit(self):
        for path in ('a.py', 'b.py'):
            (self.source / path).write_text('v1')
        base = self.sync()['project_files']
        for path in ('a.py', 'b.py'):
            (self.source / path).write_text('local')
        self.remote_edit('projects/web', 'a.py', 'dot')
        token = self.conflict(base, 'a.py')
        remote = self.remote_edit('projects/web', 'b.py', 'late edit')
        with self.assertRaises(BridgeError):
            self.sync(base, overwrite_remote=True, conflict_token=token)
        self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), remote)
        new_token = self.conflict(base, 'a.py', 'b.py')
        self.assertNotEqual(token, new_token)
        result = self.sync(base, overwrite_remote=True, conflict_token=new_token)
        self.assertEqual(result['overwritten'], ['a.py', 'b.py'])

    def test_token_expires_when_tip_changes_even_if_conflict_list_does_not(self):
        (self.source / 'a.py').write_text('base')
        base = self.sync()['project_files']
        (self.source / 'a.py').write_text('local')
        self.remote_edit('projects/web', 'a.py', 'dot')
        token = self.conflict(base, 'a.py')
        for path, content in [('b.py', 'late'), ('a.py', 'base')]:
            remote = self.remote_edit('projects/web', path, content)
            with self.assertRaises(BridgeError):
                self.sync(base, overwrite_remote=True, conflict_token=token)
            self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), remote)

    def test_confirmation_binds_the_target_and_full_plan(self):
        conflicts = [f'file{n}.txt' for n in range(25)]
        plan = [NAME, 'projects/web', 'a' * 40, 'b' * 64, ['local'], conflicts, False]
        with self.assertRaises(BridgeError) as stopped:
            repos._confirm_overlay(*plan, False, None)
        message = str(stopped.exception)
        for path in conflicts:
            self.assertIn(path, message)
        token = message.split('--conflict-token ')[1]
        repos._confirm_overlay(*plan, True, token)
        for index, change in ((0, 'alice/other'), (1, 'projects/other'), (4, ['another']),
                              (5, conflicts[:-1]), (6, True)):
            changed = plan.copy()
            changed[index] = change
            with self.assertRaises(BridgeError):
                repos._confirm_overlay(*changed, True, token)

    def test_missing_project_record_cannot_mix_unrelated_projects_silently(self):
        (self.source / 'one').write_text('one')
        old = self.sync()
        self.assertEqual(self.sync()['sha'], old['sha'])  # Identical copy can be adopted.
        (self.source / 'one').unlink()
        (self.source / 'two').write_text('two')
        token = self.conflict(None, 'projects/web', 'two')
        self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), old['sha'])
        adopted = self.sync(overwrite_remote=True, conflict_token=token)
        self.assertEqual(git(self.server, 'ls-tree', '-r', '--name-only', adopted['sha']).splitlines(),
                         ['one', 'two'])

    def test_refuse_deleted_or_rewritten_project_branch(self):
        unrelated = self.seed()
        (self.source / 'file').write_text('first')
        first = self.sync()
        (self.source / 'file').write_text('second')
        git(self.server, 'update-ref', '-d', 'refs/heads/projects/web')
        with self.assertRaises(BridgeError):
            self.sync(first['project_files'], last_sync=first['sha'])
        git(self.server, 'update-ref', 'refs/heads/projects/web', unrelated)
        with self.assertRaises(BridgeError):
            self.sync(first['project_files'], last_sync=first['sha'])
        self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), unrelated)

    def test_atomic_push_refuses_concurrent_create_and_rewind(self):
        (self.source / 'file').write_text('first')
        ref = 'refs/heads/projects/web'
        old = self.seed()

        def race(argv, **kwargs):
            if 'push' in argv:
                git(self.server, 'update-ref', ref, old)
            return self._transport(argv, **kwargs)

        with patch.object(repos, 'run', side_effect=race), self.assertRaises(BridgeError):
            self.sync()
        self.assertEqual(git(self.server, 'rev-parse', ref), old)
        self.assertIn('--force-with-lease=' + ref + ':', self.pushed[-1])
        git(self.server, 'update-ref', '-d', ref)
        first = self.sync()
        old = first['sha']
        tip = self.remote_edit('projects/web', 'dot', 'new')
        (self.source / 'file').write_text('second')
        # A plain push could fast-forward from the stale, rewound parent.
        with patch.object(repos, 'run', side_effect=race), self.assertRaises(BridgeError):
            self.sync(first['project_files'], last_sync=old)
        self.assertEqual(git(self.server, 'rev-parse', ref), old)
        self.assertIn('--force-with-lease=' + ref + ':' + tip, self.pushed[-1])
        self.assertNotIn('--force', self.pushed[-1])

    def test_lease_cannot_push_a_non_fast_forward_commit(self):
        (self.source / 'file').write_text('first')
        first = self.sync()
        (self.source / 'file').write_text('second')

        def drop_parent(argv, **kwargs):
            if 'commit-tree' in argv:
                at = argv.index('-p')
                argv = argv[:at] + argv[at + 2:]
            return self._transport(argv, **kwargs)

        with patch.object(repos, 'run', side_effect=drop_parent), self.assertRaisesRegex(BridgeError, '父提交'):
            self.sync(first['project_files'])
        self.assertEqual(len(self.pushed), 1)
        self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), first['sha'])

    def test_stop_if_project_becomes_default_before_push(self):
        (self.source / 'file').write_text('first')
        changed = dict(self.info, default_branch='projects/web')
        with patch.object(repos, 'private_repo', side_effect=[self.info, changed]):
            with self.assertRaisesRegex(BridgeError, '默认分支'):
                self.sync()
        self.assertFalse(self.pushed)

    def test_unexpected_index_removal_stops_before_push(self):
        (self.source / 'base').write_text('base')
        first = self.sync()
        (self.source / 'other').write_text('local')

        def remove(argv, **kwargs):
            if 'write-tree' in argv:
                git(kwargs['cwd'], 'update-index', '--force-remove', 'base')
            return self._transport(argv, **kwargs)

        with patch.object(repos, 'run', side_effect=remove), self.assertRaises(BridgeError):
            self.sync(first['project_files'])
        self.assertEqual(len(self.pushed), 1)
        self.assertEqual(git(self.server, 'rev-parse', 'projects/web'), first['sha'])

    def test_unknown_history_treats_differences_as_conflicts(self):
        (self.source / 'app.py').write_text('v1')
        self.sync()
        (self.source / 'app.py').write_text('other machine')
        with self.assertRaises(BridgeError):
            self.sync(None)

    def test_foreign_origin_and_missing_branch_are_refused(self):
        git(self.source, 'init', '-q')
        git(self.source, 'remote', 'add', 'origin', 'https://github.com/SomeCompany/app.git')
        (self.source / 'app.py').write_text('v1')
        with self.assertRaisesRegex(BridgeError, 'allow-foreign-origin'):
            self.sync()
        self.assertFalse(self.pushed)
        self.assertEqual(self.sync(allow_foreign_origin=True)['base'], 'projects/web')
        with self.assertRaisesRegex(BridgeError, '还没有同步'):
            repos.prepare_project(NAME, 'empty', login='Alice')
        for bad in ('Web', '-x', 'a/b', '', 'x' * 40):
            with self.assertRaises(BridgeError):
                repos.project_branch(bad)


    def test_subfolder_of_foreign_checkout_is_detected(self):
        git(self.source, 'init', '-q')
        git(self.source, 'remote', 'add', 'origin', 'git@github.com:SomeCompany/app.git')
        sub = self.source / 'packages/web'
        sub.mkdir(parents=True)
        (sub / 'index.js').write_text('ok')
        digest = repos.preview(str(sub))['digest']
        with self.assertRaisesRegex(BridgeError, 'allow-foreign-origin'):
            repos.prepare_project(NAME, 'web', login='Alice', folder=str(sub), expected_digest=digest)
        self.assertFalse(self.pushed)
        own = self.work / 'own'
        own.mkdir()
        git(own, 'init', '-q')
        git(own, 'remote', 'add', 'origin', 'https://github.com/alice/own.git')
        (own / 'a.txt').write_text('mine')
        digest = repos.preview(str(own))['digest']
        self.assertEqual(repos.prepare_project(NAME, 'own', login='Alice', folder=str(own),
                                               expected_digest=digest)['base'], 'projects/own')

    def test_local_merge_after_conflict_is_uploaded_with_overwrite_then_settles(self):
        (self.source / 'app.py').write_text('v1')
        first = self.sync()
        self.remote_edit('projects/web', 'app.py', 'dot fixed')
        (self.source / 'app.py').write_text('local edit')
        old = self.conflict(first['project_files'], 'app.py')
        (self.source / 'app.py').write_text('dot fixed + local edit')  # merged by hand
        with self.assertRaises(BridgeError):
            self.sync(first['project_files'], overwrite_remote=True, conflict_token=old)
        token = self.conflict(first['project_files'], 'app.py')
        self.assertNotEqual(old, token)
        merged = self.sync(first['project_files'], overwrite_remote=True, conflict_token=token)
        self.assertEqual(git(self.server, 'show', merged['sha'] + ':app.py'), 'dot fixed + local edit')
        self.assertEqual(self.sync(merged['project_files'])['sha'], merged['sha'])

    def test_merge_overlay_rules(self):
        base = {'same': 'A', 'local': 'A', 'remote': 'A', 'both': 'A', 'equal': 'A'}
        local = {'same': 'A', 'local': 'B', 'remote': 'A', 'both': 'B', 'equal': 'C', 'added': 'N'}
        remote = {'same': 'A', 'local': 'A', 'remote': 'R', 'both': 'R', 'equal': 'C'}
        self.assertEqual(repos.merge_overlay(local, base, remote), (['added', 'local'], ['both']))


if __name__ == '__main__':
    unittest.main()
