"""Recover --new before the first Issue POST using a temporary Git server."""
from unittest import TestCase
from unittest.mock import patch

from dotbridge import repos, tasks
from dotbridge.common import BridgeError

if __package__:
    from . import test_repos as transport
else:
    import test_repos as transport


class NewRepository(TestCase):
    def setUp(self):
        self.git = transport.Snapshots()
        self.addCleanup(self.git.doCleanups)
        self.git.setUp()
        self.git.info.update(id=123, has_issues=True)
        self.home = self.git.work / 'profile'
        self.posts = []
        self.fail_lookup = False
        mock = patch.multiple(tasks, DATA=self.home, TASKS=self.home / 'tasks',
                              PROFILE=self.home / 'profile.json', account=lambda: 'Alice', api=self.api)
        mock.start()
        self.addCleanup(mock.stop)
        tasks.configure('https://chatgpt.com/dots/demo')
        self.options = dict(repo=transport.NAME, create=True, direct=True, prompt='Check the tests')

    def api(self, path, method='GET', data=None):
        if method == 'GET' and path.startswith('repos/' + transport.NAME + '/issues?creator='):
            if self.fail_lookup:
                raise BridgeError('lookup timeout')
            return []
        self.assertEqual((method, path), ('POST', 'repos/' + transport.NAME + '/issues'))
        self.posts.append(data)
        return dict(number=42, user={'login': 'Alice'})

    def with_source(self):
        (self.git.source / 'example.py').write_text('original')
        self.options.update(folder=str(self.git.source), include_changes=True,
                            digest=repos.preview(str(self.git.source))['digest'])

    def stop_before_post(self):
        self.fail_lookup = True
        with self.assertRaisesRegex(BridgeError, '未派单'):
            tasks.send(**self.options)
        self.fail_lookup = False
        self.assertFalse(self.posts)

    def test_after_lookup_timeout_retry_reuses_auto_initialized_repo(self):
        self.stop_before_post()
        result = tasks.send(**self.options)
        self.assertEqual(result['action'], 'notify_once')
        self.assertEqual(len(self.git.created), 1)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(list(self.home.rglob('*.pending')), [])

    def test_retry_after_lookup_timeout_never_reuploads_the_source(self):
        self.with_source()
        self.stop_before_post()
        (self.git.source / 'example.py').write_text('unapproved edit')
        self.stop_before_post()
        result = tasks.send(**self.options)
        sha = tasks.get_task(result['id'])['sha']
        self.assertEqual(transport.git(self.git.server, 'show', sha + ':example.py'), 'original')
        self.assertEqual((len(self.git.created), len(self.git.pushed), len(self.posts)), (1, 1, 1))

    def test_replaced_repo_or_advanced_branch_never_gets_an_issue(self):
        self.stop_before_post()
        self.git.info['id'] += 1
        with self.assertRaisesRegex(BridgeError, '原私库'):
            tasks.send(**self.options)
        self.git.info['id'] -= 1
        self.git.remote_edit('trunk', 'file', 'new')
        with self.assertRaisesRegex(BridgeError, '起点'):
            tasks.send(**self.options)
        self.assertEqual(len(self.git.created), 1)
        self.assertFalse(self.posts)

    def test_unknown_creation_reply_blocks_same_name_even_with_different_request(self):
        def lost(*args, **kwargs):
            reply = self.git._api(*args, **kwargs)
            if args[0] == 'user/repos':
                raise BridgeError('timeout')
            return reply

        with patch.object(repos, 'api', side_effect=lost), self.assertRaisesRegex(BridgeError, '核对'):
            tasks.send(**self.options)
        for variant in [{}, {'prompt': 'Another'}, {'request_id': '1' * 12}]:
            with self.assertRaises(BridgeError):
                tasks.send(**dict(self.options, **variant))
        self.assertEqual(len(self.git.created), 1)
        self.assertFalse(self.posts)

    def test_same_name_replacement_before_push_blocks_all_uploads(self):
        self.with_source()
        def replaced(*args, **kwargs):
            reply = self.git._api(*args, **kwargs)
            if args[0] == 'user/repos':
                return dict(reply, id=456)
            return reply
        with patch.object(repos, 'api', side_effect=replaced), self.assertRaises(BridgeError):
            tasks.send(**self.options)
        with self.assertRaises(BridgeError):
            tasks.send(**self.options)
        self.assertEqual((len(self.git.created), self.git.pushed, self.posts), (1, [], []))

    def test_same_name_replacement_during_issue_lookup_is_not_used(self):
        def replace(*args, **kwargs):
            if 'issues?' in args[0]:
                self.git.info['id'] = 456
            return self.api(*args, **kwargs)
        with patch.object(tasks, 'api', side_effect=replace), self.assertRaises(BridgeError):
            tasks.send(**self.options)
        with self.assertRaises(BridgeError):
            tasks.send(**self.options)
        self.assertEqual(len(self.git.created), 1)
        self.assertFalse(self.posts)

    def test_unknown_response_cannot_be_confirmed_just_by_the_repo_name(self):
        def unverified(*args, **kwargs):
            result = self.git._api(*args, **kwargs)
            return None if args[0] == 'user/repos' else result
        with patch.object(repos, 'api', side_effect=unverified), self.assertRaises(BridgeError):
            tasks.send(**self.options)
        with self.assertRaises(BridgeError):
            tasks.send(**self.options)
        self.assertEqual(len(self.git.created), 1)
        self.assertFalse(self.posts)

    def test_lost_push_response_can_be_verified_without_a_second_push(self):
        self.with_source()
        def lost(argv, **kwargs):
            response = self.git._transport(argv, **kwargs)
            if 'push' in argv:
                raise BridgeError('lost push reply')
            return response
        with patch.object(repos, 'run', side_effect=lost), self.assertRaises(BridgeError):
            tasks.send(**self.options)
        result = tasks.send(**self.options)
        self.assertEqual(result['action'], 'notify_once')
        self.assertEqual((len(self.git.created), len(self.git.pushed), len(self.posts)), (1, 1, 1))

    def test_failure_before_creation_does_not_reserve_the_name(self):
        self.with_source()
        with self.assertRaisesRegex(BridgeError, '预览'):
            tasks.send(**dict(self.options, digest='a' * 64))
        self.assertFalse(self.git.created)
        self.assertEqual(tasks.send(**self.options)['action'], 'notify_once')
        self.assertEqual(len(self.git.created), 1)
