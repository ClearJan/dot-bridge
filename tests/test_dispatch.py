"""Offline tests of single-shot dispatch, replay and CLI handoff."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from dotbridge import cli, review, tasks
from dotbridge.common import BridgeError


class Fixture(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root=root
        self.created=[]
        self.listed=[]
        self.list_paths=[]
        self.info={'full_name':'User/private','private':True,'has_issues':True}
        def api(path,method='GET',data=None):
            if path=='repos/User/private/issues' and method=='POST':
                self.created.append(data)
                return {'number':42,'user':{'login':'User'}}
            if path.startswith('repos/User/private/issues?creator=User&state=all&since=') and method=='GET':
                self.list_paths.append(path)
                return list(self.listed)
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
        # Never reach the real network when deduplication asks for live state.
        live=patch.object(tasks.review,'status',side_effect=BridgeError('offline'))
        self.live=live.start()
        self.addCleanup(live.stop)


class Handoff(Fixture):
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


class Recovery(Fixture):
    """Deduplication chain, uncertain writes and reconcile."""

    def plain(self, **extra):
        return tasks.send(repo='User/private', prompt='Fix the failing tests', direct=True, **extra)

    def lose_post(self, created=True):
        def lost(path, method='GET', data=None):
            if method == 'POST':
                if created:
                    self.created.append(data)
                raise BridgeError('timeout')
            return self.api(path, method, data)
        with patch.object(tasks, 'api', lost), self.assertRaisesRegex(BridgeError, 'reconcile'):
            self.plain()
        pending, = self.root.glob('*.pending')
        return pending

    def issue(self, number=42):
        data = self.created[0]
        return dict(number=number, title=data['title'], body=data['body'], user={'login': 'User'},
                    html_url=f'https://github.com/User/private/issues/{number}')

    def test_same_text_is_deduplicated_while_active_and_reopened_after_finish(self):
        first = self.plain()
        self.assertEqual(first['action'], 'notify_once')
        again = self.plain()  # Live state unknown: never create a second ticket.
        self.assertEqual((again['action'], again['id']), ('check_existing', first['id']))
        self.live.side_effect = None
        self.live.return_value = dict(state='open', blocked_by=None)
        self.assertEqual(self.plain()['action'], 'check_existing')
        self.live.return_value = dict(state='merged', blocked_by=None)
        second = self.plain()
        self.assertEqual(second['action'], 'notify_once')
        self.assertNotEqual(second['id'], first['id'])
        self.assertEqual(len(self.created), 2)
        # The chain is deterministic: the next number depends only on the request.
        self.assertEqual(second['id'], tasks.fingerprint(
            tasks.get_task(first['id'])['request_hash'], first['id'])[:12])
        self.live.side_effect = lambda t: dict(
            state='merged' if t['id'] == first['id'] else 'open', blocked_by=None)
        self.assertEqual(self.plain()['id'], second['id'])
        fresh = self.plain(fresh=True)
        self.assertEqual(fresh['action'], 'notify_once')
        self.assertNotIn(fresh['id'], (first['id'], second['id']))
        self.assertEqual(len(self.created), 3)

    def test_fresh_and_project_options_are_validated(self):
        for extra in (dict(fresh=True, request_id='a' * 12), dict(overwrite_remote=True),
                      dict(allow_foreign_origin=True), dict(project='Bad Name')):
            with self.subTest(extra=extra), self.assertRaises(BridgeError):
                self.plain(**extra)
        with self.assertRaises(BridgeError):
            tasks.send(repo='User/private', prompt='x', fresh=True)
        self.assertEqual(self.created, [])

    def test_lost_post_is_recovered_by_reconcile_without_reposting(self):
        pending = self.lose_post()
        nonce = pending.stem
        with self.assertRaisesRegex(BridgeError, 'reconcile'):
            self.plain()
        self.listed = [self.issue()]
        result = tasks.reconcile(nonce)
        self.assertEqual(result['action'], 'recovered')  # Live state is offline in this test.
        self.assertFalse(pending.exists())
        task = tasks.get_task(nonce)
        self.assertEqual(task['issue_url'], 'https://github.com/User/private/issues/42')
        self.assertEqual(self.plain()['action'], 'check_existing')
        self.assertEqual(len(self.created), 1)
        self.assertEqual(tasks.reconcile(nonce)['action'], 'nothing_pending')

    def test_reconcile_refuses_duplicates_and_edited_issues(self):
        pending = self.lose_post()
        self.listed = [self.issue(42), self.issue(43)]
        with self.assertRaisesRegex(BridgeError, '多张'):
            tasks.reconcile(pending.stem)
        self.listed = [dict(self.issue(), body='edited')]
        with self.assertRaisesRegex(BridgeError, '改动'):
            tasks.reconcile(pending.stem)
        self.assertTrue(pending.exists())

    def test_absent_issue_needs_waiting_and_explicit_flag(self):
        pending = self.lose_post(created=False)
        with self.assertRaisesRegex(BridgeError, '分钟'):
            tasks.reconcile(pending.stem, clear_absent=True)
        data = json.loads(pending.read_text())
        data['started'] = '2000-01-01T00:00:00+00:00'
        pending.write_text(json.dumps(data))
        with self.assertRaisesRegex(BridgeError, 'clear-absent'):
            tasks.reconcile(pending.stem)
        self.assertTrue(pending.exists())
        self.assertEqual(tasks.reconcile(pending.stem, clear_absent=True)['action'], 'cleared')
        self.assertEqual(self.plain()['action'], 'notify_once')
        self.assertEqual(len(self.created), 1)

    def test_old_or_preparing_markers(self):
        (self.root / ('a' * 12 + '.pending')).write_text(json.dumps(
            dict(id='a' * 12, repo='User/private', started='2000-01-01T00:00:00+00:00', phase='preparing')))
        self.assertEqual(tasks.reconcile('a' * 12)['action'], 'cleared')
        # A marker from an older release has no phase: treat it as a possible write.
        (self.root / ('b' * 12 + '.pending')).write_text(json.dumps(
            dict(id='b' * 12, repo='User/private', started='2000-01-01T00:00:00+00:00')))
        with self.assertRaisesRegex(BridgeError, 'clear-absent'):
            tasks.reconcile('b' * 12)

    def test_existing_issue_found_before_post_is_never_duplicated(self):
        pending = self.lose_post()
        pending.unlink()  # Simulate a marker removed by hand.
        self.listed = [self.issue()]
        with self.assertRaisesRegex(BridgeError, '已有编号'):
            self.plain()
        self.assertEqual(len(self.created), 1)
        self.assertEqual(tasks.reconcile(pending.stem)['action'], 'recovered')

    def test_listing_failure_before_post_does_not_write(self):
        def broken(path, method='GET', data=None):
            if method == 'GET':
                raise BridgeError('network down')
            return self.api(path, method, data)
        with patch.object(tasks, 'api', broken), self.assertRaisesRegex(BridgeError, '未派单'):
            self.plain()
        self.assertEqual(self.created, [])
        self.assertEqual(list(self.root.glob('*.pending')), [])


class Projects(Fixture):
    def setUp(self):
        super().setUp()
        self.folder = self.root / 'website'
        self.folder.mkdir()
        self.calls = []

        def fake(repo, slug, **options):
            self.calls.append(options)
            files = None if options['folder'] is None else {'a.txt': '100644 ' + '1' * 40}
            return dict(repo=repo, base='projects/' + slug, sha='d' * 40, default_branch='main',
                        created=False, project=slug, project_files=files, overwritten=[])
        stub = patch.object(tasks.repos, 'prepare_project', side_effect=fake)
        stub.start()
        self.addCleanup(stub.stop)

    def dispatch(self, **extra):
        options = dict(repo='User/private', prompt='Improve the homepage', direct=True, project='web')
        options.update(extra)
        return tasks.send(**options)

    def test_project_sync_records_local_manifest_and_targets_project_branch(self):
        first = self.dispatch(folder=str(self.folder), include_changes=True, digest='e' * 64)
        task = tasks.get_task(first['id'])
        self.assertEqual((task['base'], task['project']), ('projects/web', 'web'))
        self.assertIn('- 项目 `web`', self.created[0]['body'])
        self.assertIn('PR 目标 `projects/web`', self.created[0]['body'])
        state = tasks.project_state('web', 'User')
        self.assertEqual(state['folder'], str(self.folder.resolve()))
        self.assertEqual(state['files'], {'a.txt': '100644 ' + '1' * 40})
        self.assertIsNone(self.calls[0]['base_files'])
        self.assertNotIn('project_files', task)
        # The next sync uses the recorded manifest as the three-way base.
        self.dispatch(prompt='Second task', folder=str(self.folder), include_changes=True, digest='f' * 64)
        self.assertEqual(self.calls[1]['base_files'], state['files'])
        self.assertEqual(self.calls[1]['last_sync'], state['last_sync'])
        listing = tasks.projects()
        self.assertEqual(listing[0]['branch'], 'projects/web')
        self.assertEqual(listing[0]['files'], 1)

    def test_project_name_is_bound_to_one_folder_and_repo(self):
        self.dispatch(folder=str(self.folder), include_changes=True, digest='e' * 64)
        other = self.root / 'other'
        other.mkdir()
        with self.assertRaisesRegex(BridgeError, '另一个文件夹'):
            self.dispatch(prompt='x', folder=str(other), include_changes=True, digest='e' * 64)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(list(self.root.glob('*.pending')), [])

    def test_project_dedupe_does_not_change_earlier_ticket_numbers(self):
        plain = tasks.send(repo='User/private', prompt='Improve the homepage', direct=True)
        project = self.dispatch()
        self.assertNotEqual(plain['id'], project['id'])
        self.assertEqual(self.calls[0]['folder'], None)
        with self.assertRaises(BridgeError):
            self.dispatch(create=True)

    def test_project_sync_flags_do_not_bypass_dedupe(self):
        first = self.dispatch(folder=str(self.folder), include_changes=True, digest='e' * 64,
                              overwrite_remote=True, conflict_token='a' * 64, allow_foreign_origin=True)
        self.assertEqual(self.calls[0]['conflict_token'], 'a' * 64)
        again = self.dispatch(folder=str(self.folder), include_changes=True, digest='e' * 64)
        self.assertEqual((again['action'], again['id']), ('check_existing', first['id']))
        self.assertEqual(len(self.created), 1)

    def test_overwrite_needs_complete_confirmation_before_sync(self):
        args = dict(folder=str(self.folder), include_changes=True, digest='e' * 64)
        for flags in (dict(overwrite_remote=True), dict(conflict_token='a' * 64),
                      dict(overwrite_remote=True, conflict_token='wrong')):
            with self.subTest(flags=flags), self.assertRaises(BridgeError):
                self.dispatch(**args, **flags)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.created, [])
        self.assertEqual(list(self.root.glob('*.pending')), [])

    def test_cli_forwards_confirmation_and_checks_last_sync(self):
        args = ['dispatch', '--repo', 'User/private', '--project', 'web', '--folder', str(self.folder),
                '--digest', 'e' * 64, '--overwrite-remote', '--conflict-token', 'b' * 64]
        cli.execute(cli.parser().parse_args([*args, '--prompt', 'First']))
        self.assertEqual(self.calls[0]['conflict_token'], 'b' * 64)
        record = tasks._project_file('web')
        damaged = tasks.load(record)
        del damaged['last_sync']
        tasks.save(record, damaged)
        with self.assertRaises(BridgeError):
            cli.execute(cli.parser().parse_args([*args, '--prompt', 'Second']))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.created), 1)


class Polish(Fixture):
    """Regressions found in the final review."""

    def plain(self, **extra):
        return tasks.send(repo='User/private', prompt='Fix the failing tests', direct=True, **extra)

    def invoke(self, *argv):
        return cli.execute(cli.parser().parse_args(argv))

    def test_cleared_marker_rechecks_from_the_original_attempt(self):
        def lost(path, method='GET', data=None):
            if method == 'POST':
                raise BridgeError('timeout')
            return self.api(path, method, data)
        with patch.object(tasks, 'api', lost), self.assertRaises(BridgeError):
            self.plain()
        pending, = self.root.glob('*.pending')
        data = json.loads(pending.read_text())
        data['started'] = '2000-01-01T00:00:00+00:00'
        pending.write_text(json.dumps(data))
        self.assertEqual(tasks.reconcile(pending.stem, clear_absent=True)['action'], 'cleared')
        absent = self.root / (pending.stem + '.absent')
        self.assertTrue(absent.exists())
        self.list_paths.clear()
        self.assertEqual(self.plain()['action'], 'notify_once')
        # The check before POST must reach back 30 days before the first attempt.
        self.assertIn('since=1999-12-02T00:00:00Z', self.list_paths[0])
        self.assertFalse(absent.exists())

    def test_reconcile_recovers_old_issue_found_after_clear_absent(self):
        def lost_after_create(path, method='GET', data=None):
            if method == 'POST':
                self.created.append(data)
                raise BridgeError('timeout')
            return self.api(path, method, data)
        with patch.object(tasks, 'api', lost_after_create), self.assertRaises(BridgeError):
            self.plain()
        pending, = self.root.glob('*.pending')
        nonce = pending.stem
        data = json.loads(pending.read_text())
        data['started'] = '2000-01-01T00:00:00+00:00'
        pending.write_text(json.dumps(data))
        self.assertEqual(tasks.reconcile(nonce, clear_absent=True)['action'], 'cleared')
        absent = self.root / (nonce + '.absent')
        self.assertTrue(absent.exists())
        # Issue was actually created back in 2000; retrying send must stop and keep first_started.
        issue = dict(number=42, title=self.created[0]['title'], body=self.created[0]['body'],
                     user={'login': 'User'}, html_url='https://github.com/User/private/issues/42')
        self.listed = [issue]
        self.list_paths.clear()
        with self.assertRaisesRegex(BridgeError, '已有编号'):
            self.plain()
        self.assertEqual(len(self.created), 1)
        self.assertIn('since=1999-12-02T00:00:00Z', self.list_paths[-1])
        self.list_paths.clear()
        recovered = tasks.reconcile(nonce)
        self.assertEqual(recovered['action'], 'recovered')
        self.assertIn('since=1999-12-02T00:00:00Z', self.list_paths[-1])
        self.assertFalse(pending.exists())
        self.assertFalse(absent.exists())
        self.assertEqual(tasks.get_task(nonce)['issue'], 42)

    def test_live_state_is_saved_and_merged_tickets_are_not_queried_again(self):
        first = self.plain()
        self.live.side_effect = None
        self.live.return_value = dict(state='open', blocked_by=None, pr_number=3)
        again = self.plain()
        self.assertEqual((again['action'], again['state']), ('check_existing', 'open'))
        self.assertEqual(tasks.get_task(first['id'])['state'], 'open')
        self.live.return_value = dict(state='merged', blocked_by=None)
        second = self.plain()
        self.assertEqual(tasks.get_task(first['id'])['state'], 'merged')
        self.live.reset_mock()
        self.live.return_value = dict(state='open', blocked_by=None)
        self.assertEqual(self.plain()['id'], second['id'])
        self.assertEqual([c.args[0]['id'] for c in self.live.call_args_list], [second['id']])

    def test_unknown_live_state_is_reported_as_unknown(self):
        self.plain()
        self.assertEqual(self.plain()['state'], 'unknown')

    def test_batch_merge_needs_verified_lineage_before_redispatch(self):
        first = self.plain()
        ticket = first['id']
        with patch.object(review, 'progress_many', return_value={ticket: dict(state='merged')}):
            self.invoke('list', '--refresh')
        self.assertIs(tasks.get_task(ticket)['verified'], False)
        self.assertEqual(self.plain()['state'], 'unknown')  # Cannot verify while offline.
        self.live.side_effect = None
        self.live.return_value = dict(state='changed', blocked_by='lineage')
        self.assertEqual(self.plain()['state'], 'changed')
        self.assertEqual(len(self.created), 1)
        self.live.return_value = dict(state='merged', blocked_by=None)
        self.assertNotEqual(self.plain()['id'], ticket)

    def test_slow_list_does_not_replace_a_newer_verified_status(self):
        ticket = self.plain()['id']
        self.live.side_effect = None
        self.live.return_value = dict(state='changed', blocked_by='lineage', pr_number=101)
        def progress(items):
            tasks.refresh(ticket)  # Another client finished after the batch read its snapshot.
            return {ticket: dict(state='open', pr_number=99)}
        with patch.object(review, 'progress_many', side_effect=progress):
            result = self.invoke('list', '--refresh')
        record = tasks.get_task(ticket)
        self.assertEqual(result['refreshed'], 0)
        self.assertEqual((record['state'], record['blocked_by'], record['pr_number']),
                         ('changed', 'lineage', 101))
        self.assertIs(record['verified'], True)

    def test_slow_status_does_not_overwrite_a_newer_result(self):
        ticket = self.plain()['id']
        def racing_status(task):
            with patch.object(review, 'status', return_value=dict(state='changed', blocked_by='lineage')):
                tasks.refresh(ticket)
            return dict(state='open', blocked_by=None)
        self.live.side_effect = racing_status
        with self.assertRaisesRegex(BridgeError, '已更新'):
            tasks.refresh(ticket)
        self.assertEqual(tasks.get_task(ticket)['blocked_by'], 'lineage')

    def test_chain_longer_than_64_still_deduplicates(self):
        self.live.side_effect = None
        self.live.return_value = dict(state='merged', blocked_by=None)
        tickets = [self.plain()['id'] for _ in range(66)]
        self.assertEqual(len(set(tickets)), 66)
        self.assertEqual(self.live.call_count, 65)
        self.live.return_value = dict(state='working', blocked_by=None)
        self.assertEqual(self.plain()['id'], tickets[-1])
        self.assertEqual(len(self.created), 66)

    def test_bad_chain_cycle_cannot_post_another_issue(self):
        ticket = self.plain()['id']
        request_hash = tasks.get_task(ticket)['request_hash']
        with patch.object(tasks, 'fingerprint', return_value=request_hash), self.assertRaises(BridgeError):
            self.plain(fresh=True)
        self.assertEqual(len(self.created), 1)

    def test_refresh_keeps_blocked_tickets_and_batches_requests(self):
        ids = [tasks.send(repo='User/private', prompt=f'Task {n}', direct=True)['id'] for n in range(27)]
        blocked = tasks.TASKS / (ids[0] + '.json')
        record = json.loads(blocked.read_text())
        record.update(state='changed', blocked_by='lineage')
        blocked.write_text(json.dumps(record))
        def progress(items):
            return {t['id']: dict(state='open', pr_url='u', pr_number=1) for t in items}
        with patch.object(review, 'progress_many', side_effect=progress) as batch:
            result = self.invoke('list', '--refresh')
        self.assertEqual(batch.call_count, 2)
        self.assertEqual(result['refreshed'], 27)
        states = {row['id']: row['state'] for row in result['tasks']}
        self.assertEqual(states[ids[0]], 'changed')
        self.assertEqual(states[ids[1]], 'open')
        self.assertTrue(all(row['checked_at'] for row in result['tasks']))
        self.assertEqual(json.loads(blocked.read_text())['blocked_by'], 'lineage')

    def test_cli_reconcile_projects_fresh_and_project_dispatch(self):
        self.assertEqual(self.invoke('projects'), [])
        with self.assertRaises(BridgeError):
            self.invoke('reconcile', 'a' * 12)
        first = self.invoke('dispatch', '--repo', 'User/private', '--prompt', 'Same text')
        self.assertEqual(self.invoke('reconcile', first['id'])['action'], 'nothing_pending')
        fresh = self.invoke('dispatch', '--repo', 'User/private', '--prompt', 'Same text', '--fresh')
        self.assertNotEqual(fresh['id'], first['id'])
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
            cli.parser().parse_args(['send', '--repo', 'User/private', '--fresh'])
        self.assertEqual(error.exception.code, 2)
        self.assertIn('--fresh', stderr.getvalue())
        folder = self.root / 'site'
        folder.mkdir()
        meta = dict(repo='User/private', base='projects/site', sha='d' * 40, default_branch='main',
                    created=False, project='site', project_files={'a': '100644 ' + '1' * 40},
                    overwritten=[])
        with patch.object(tasks.repos, 'prepare_project', return_value=meta) as sync:
            task = self.invoke('dispatch', '--repo', 'User/private', '--project', 'site',
                               '--folder', str(folder), '--digest', 'a' * 64, '--prompt', 'Polish')
        self.assertEqual(task['action'], 'notify_once')
        self.assertEqual(sync.call_args.kwargs['folder'], str(folder))
        self.assertEqual(self.invoke('projects')[0]['slug'], 'site')
        with self.assertRaises(BridgeError):
            self.invoke('dispatch', '--repo', 'User/private', '--prompt', 'x', '--overwrite-remote')
        self.assertEqual(len(self.created), 3)

    def test_sandbox_permission_error_on_local_data_never_masquerades_as_empty(self):
        denied = PermissionError(1, 'Operation not permitted')
        with patch.object(tasks.os, 'listdir', side_effect=denied):
            with self.assertRaisesRegex(BridgeError, '沙箱'):
                tasks.history()
            with self.assertRaisesRegex(BridgeError, '沙箱'):
                tasks.projects()
        with patch.object(Path, 'stat', side_effect=denied):
            with self.assertRaisesRegex(BridgeError, '沙箱'):
                tasks.read_profile('User')
