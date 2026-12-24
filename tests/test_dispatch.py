"""Offline tests of single-shot dispatch, replay and CLI handoff."""
import io
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from dotbridge import cli, tasks
from dotbridge.common import BridgeError


class Handoff(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root=root
        self.created=[]
        self.info={'full_name':'User/private','private':True,'has_issues':True}
        def api(path,method='GET',data=None):
            if path=='repos/User/private/issues' and method=='POST':
                self.created.append(data)
                return {'number':42,'user':{'login':'User'}}
            raise AssertionError(path)
        self.api=api
        settings = patch.multiple(tasks, DATA=root, PROFILE=root/'profile.json',
            TASKS=root/'tasks',api=api, account=lambda: 'User', private_repo=lambda r:self.info)
        settings.start()
        self.addCleanup(settings.stop)
        self.meta=dict(repo='User/private',sha='c'*40,base='main',default_branch='main',created=False)
        stub=patch.object(tasks.repos,'prepare',return_value=self.meta)
        self.prepare=stub.start()
        self.addCleanup(stub.stop)
        self.req=dict(repo='User/private',prompt='Add two unit tests',request_id='f' * 12)
        self.cfg=tasks.configure('https://chatgpt.com/dots/this~test')

    def test_delivery_is_on_demand_no_prompt_or_password_in_profile(self):
        first=tasks.send(**self.req)
        self.assertEqual(first['state'],'queued')
        self.assertEqual(first['issue_url'],'https://github.com/User/private/issues/42')
        self.assertNotIn('dot_url',first)
        self.assertIn(first['issue_url'],first['handoff'])
        self.assertIn('DOT-ACK '+first['id'],self.created[0]['body'])
        self.assertIn('dot/'+first['id'],self.created[0]['body'])
        self.assertIn(self.req['prompt'],self.created[0]['body'])
        self.assertNotIn(self.req['prompt'],tasks.PROFILE.read_text())
        self.assertEqual(tasks.history()[0]['id'],first['id'])
        self.assertNotIn(self.cfg['dot_url'], (tasks.TASKS/(first['id']+'.json')).read_text())
        self.assertEqual(tasks.PROFILE.stat().st_mode&0o777,0o600)

    def test_retry_reuses_existing_result(self):
        tasks.send(**self.req)
        self.assertTrue(tasks.send(**self.req)['replay'])
        self.assertEqual(len(self.created),1)

    def test_uncertain_write_not_repeated(self):
        def fail(path,method='GET',data=None):
            if method=='POST':
                raise BridgeError('timeout')
            return self.api(path,method,data)
        with patch.object(tasks,'api',fail):
            with self.assertRaises(BridgeError):
                tasks.send(**self.req)
        with self.assertRaises(BridgeError):
            tasks.send(**self.req)
        self.assertEqual(self.created,[])

    def test_credentials_and_invalid_names_rejected(self):
        for bad in [dict(prompt='ghp_'+'a'*30),dict(repo='../bad'),dict(prompt='  '),
                    dict(folder='/tmp'),dict(repo='User/.git'),dict(request_id='../path')]:
            with self.assertRaises(BridgeError):
                tasks.send(**(self.req|bad))
        self.prepare.assert_not_called()
        self.assertEqual(self.created,[])

    def test_reject_wrong_account_url_and_disabled_issues(self):
        with self.assertRaises(BridgeError):
            tasks.configure('https://chatgpt.com.evil.example/dots/fake')
        with patch.object(tasks,'account',return_value='other'):
            with self.assertRaises(BridgeError):
                tasks.send(**self.req)
        self.info['has_issues']=False
        with self.assertRaises(BridgeError):
            tasks.send(**self.req)
        self.prepare.assert_not_called()

    def invoke(self, *argv):
        return cli.execute(cli.parser().parse_args(argv))

    def test_cli_stdin_and_resuming_handoff_do_not_write_twice(self):
        with patch('sys.stdin', io.StringIO('Review the tests\n$HOME')):
            task = self.invoke('send', '--repo', self.req['repo'], '--request-id', self.req['request_id'])
        self.assertIn('    $HOME', self.created[0]['body'])
        self.assertEqual(self.invoke('handoff', task['id']), task['handoff'])
        self.assertNotIn('dot_url', task)
        self.assertEqual(self.invoke('destination'), self.cfg['dot_url'])
        listing = self.invoke('list')
        self.assertEqual(listing[0]['id'], task['id'])
        self.assertNotIn('handoff', listing[0])
        self.assertEqual(len(self.created), 1)

    def test_cli_rejects_unpreviewed_upload(self):
        with self.assertRaises(BridgeError):
            self.invoke('send', '--repo', 'demo', '--new', '--folder', str(self.root))
        self.prepare.assert_not_called()
        self.assertEqual(self.created, [])

    def test_wrong_account_cannot_read_original_handoff_or_history(self):
        ticket = tasks.send(**self.req)['id']
        with patch.object(tasks, 'account', return_value='SomeoneElse'):
            for args in [('list',), ('handoff', ticket), ('destination',), ('status', ticket)]:
                with self.subTest(command=args[0]), self.assertRaises(BridgeError):
                    self.invoke(*args)
        self.assertEqual(len(self.created), 1)

    def test_resume_verifies_original_ticket_and_never_reposts(self):
        first = tasks.send(**self.req, direct=True)
        source = dict(self.created[0], user={'login': 'User'}, number=42, state='open', comments=0)
        with patch.object(tasks.review, 'status', return_value={'state': 'queued'}) as status, \
                patch.object(tasks, 'api', return_value=source) as read:
            self.assertEqual(first, self.invoke('resume', first['id']))
            read.assert_called_once_with('repos/User/private/issues/42')
            for change in (dict(comments=1), dict(state='closed'), dict(number=12), dict(body='changed'),
                           dict(title='changed'), dict(user={'login': 'other'}), dict(pull_request={})):
                read.return_value = dict(source, **change)
                with self.subTest(change=change), self.assertRaises(BridgeError):
                    self.invoke('resume', first['id'])
            read.reset_mock()
            for state in ('working', 'blocked', 'changed', 'open', 'merged', 'closed'):
                status.return_value = dict(state=state, message='stop')
                with self.subTest(state=state), self.assertRaises(BridgeError):
                    self.invoke('resume', first['id'])
            read.assert_not_called()
        self.assertEqual(len(self.created), 1)

    def test_resume_after_rebinding_stops_before_reading_remote(self):
        first = tasks.send(**self.req, direct=True)
        tasks.configure('https://chatgpt.com/dots/other')
        with patch.object(tasks.review, 'status') as check, self.assertRaises(BridgeError):
            self.invoke('resume', first['id'])
        check.assert_not_called()
        self.assertNotIn('dot_url', tasks.send(**self.req, direct=True))

    def test_dispatch_current_requires_known_origin(self):
        with patch.object(tasks, 'local_repo', return_value=''):
            with self.assertRaises(BridgeError):
                self.invoke('dispatch', '--prompt', 'test')
            with self.assertRaises(BridgeError):
                self.invoke('dispatch', '--new', '--prompt', 'test')
            self.assertFalse(self.created)
        with patch.object(tasks, 'local_repo', return_value=self.req['repo']):
            first = self.invoke('dispatch', '--prompt', 'test')
        second = self.invoke('dispatch', '--repo', self.req['repo'], '--prompt', 'test')
        self.assertEqual(first['id'], second['id'])
        self.assertTrue(second['replay'])
        self.assertEqual(len(self.created), 1)
