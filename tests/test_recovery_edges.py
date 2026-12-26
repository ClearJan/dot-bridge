"""Late, edited and retried Issues, using only the temporary dispatch fixture."""
from unittest.mock import patch

from dotbridge import tasks
from dotbridge.common import BridgeError

if __package__:
    from .test_dispatch import Fixture
else:
    from test_dispatch import Fixture


class LateIssues(Fixture):
    def setUp(self):
        super().setUp()
        self.options = dict(repo='User/private', prompt='Run the tests', direct=True)

    def lose_reply(self):
        def api(path, method='GET', data=None):
            if method == 'POST':
                self.created.append(data)
                raise BridgeError('timeout')
            return self.api(path, method, data)

        with patch.object(tasks, 'api', api), self.assertRaisesRegex(BridgeError, 'reconcile'):
            tasks.send(**self.options)
        pending, = self.root.glob('*.pending')
        self.pending = pending
        self.ticket = pending.stem
        self.issue = dict(self.created[-1], number=42, user={'login': 'User'}, state='open', comments=0)
        record = tasks.load(pending)
        record['started'] = '2000-01-01T00:00:00+00:00'
        tasks.save(pending, record)

    def clear(self):
        result = tasks.reconcile(self.ticket, clear_absent=True)
        self.assertEqual(result['action'], 'cleared')
        self.assertFalse(self.pending.exists())

    def test_late_original_is_recovered_before_upload_even_when_base_moved(self):
        self.options.update(include_changes=True, folder=str(self.root), digest='a' * 64)
        self.lose_reply()
        first = tasks.load(self.pending)['task']
        self.clear()
        self.meta['sha'] = 'b' * 40
        self.listed = [self.issue]
        with self.assertRaisesRegex(BridgeError, '已有编号'):
            tasks.send(**self.options)
        self.prepare.assert_called_once()
        self.live.side_effect = None
        self.live.return_value = {'state': 'queued'}
        with patch.object(tasks, 'api', side_effect=[self.listed, self.issue]):
            result = tasks.reconcile(self.ticket)
        self.assertEqual((result['action'], result['replay']), ('notify_once', False))
        self.assertIn(first['sha'], result['handoff'])
        task = tasks.get_task(self.ticket)
        for key in ('sha', 'base', 'created_at', 'issue_hash', 'request_hash'):
            self.assertEqual(task[key], first[key])
        self.assertEqual(len(self.created), 1)
        self.assertFalse(self.pending.with_suffix('.absent').exists())

    def test_original_can_surface_during_preparation_or_after_another_clear(self):
        self.lose_reply()
        first_issue = self.issue
        self.clear()
        self.meta['sha'] = 'b' * 40
        self.lose_reply()
        self.clear()
        self.meta['sha'] = 'd' * 40

        def prepare(*args, **kwargs):
            self.listed = [first_issue]
            return self.meta

        self.prepare.side_effect = prepare
        with self.assertRaisesRegex(BridgeError, '已有编号'):
            tasks.send(**self.options)
        self.assertEqual(tasks.reconcile(self.ticket)['action'], 'recovered')
        self.assertEqual(tasks.get_task(self.ticket)['sha'], 'c' * 40)
        self.assertEqual(len(self.created), 2)

    def test_edited_title_is_not_absence_and_cannot_be_cleared_or_reposted(self):
        self.lose_reply()
        self.listed = [dict(self.issue, title='Changed title')]
        with self.assertRaisesRegex(BridgeError, '改动'):
            tasks.reconcile(self.ticket, clear_absent=True)
        self.assertTrue(self.pending.exists())
        with self.assertRaisesRegex(BridgeError, 'reconcile'):
            tasks.send(**self.options)
        self.assertEqual(len(self.created), 1)

    def test_edited_title_also_stops_retry_after_clear(self):
        self.lose_reply()
        self.clear()
        self.listed = [dict(self.issue, title='Renamed')]
        with self.assertRaisesRegex(BridgeError, '已有编号'):
            tasks.send(**self.options)
        with self.assertRaisesRegex(BridgeError, '改动'):
            tasks.reconcile(self.ticket, clear_absent=True)
        self.assertEqual(len(self.created), 1)

    def test_cleared_number_is_still_bound_to_the_request(self):
        self.options['request_id'] = 'a' * 12
        self.lose_reply()
        self.clear()
        with self.assertRaisesRegex(BridgeError, '请求编号'):
            tasks.send(**dict(self.options, prompt='Different request'))
        self.prepare.assert_called_once()
        self.assertEqual(len(self.created), 1)

    def test_accepted_ticket_recovers_the_record_without_a_notification(self):
        self.lose_reply()
        self.listed = [self.issue]
        self.live.side_effect = None
        self.live.return_value = {'state': 'working', 'message': 'ACK'}
        result = tasks.reconcile(self.ticket)
        self.assertEqual((result['action'], result['replay']), ('recovered', True))
        self.assertNotIn('handoff', result)
        self.assertNotIn('dot_url', result)
        self.assertEqual(tasks.get_task(self.ticket)['issue'], 42)

    def test_send_without_explicit_id_does_not_bypass_pending_marker(self):
        self.options['direct'] = False
        self.lose_reply()
        with self.assertRaisesRegex(BridgeError, 'reconcile'):
            tasks.send(**self.options)
        self.assertEqual(len(self.created), 1)

    def test_clear_does_not_let_a_different_author_claim_an_issue(self):
        self.lose_reply()
        self.clear()
        self.listed = [dict(self.issue, user={'login': 'Other'})]
        with self.assertRaisesRegex(BridgeError, '已有编号'):
            tasks.send(**self.options)
        with self.assertRaisesRegex(BridgeError, '作者'):
            tasks.reconcile(self.ticket)
        self.assertTrue(self.pending.exists())
        self.assertFalse(tasks.TASKS.exists())

    def test_legacy_cleared_record_still_searches_back_to_first_attempt(self):
        self.lose_reply()
        self.clear()
        absent = self.pending.with_suffix('.absent')
        record = tasks.load(absent)
        record.pop('attempts', None)
        tasks.save(absent, record)
        self.listed = [self.issue]
        with self.assertRaisesRegex(BridgeError, '已有编号'):
            tasks.send(**self.options)
        self.assertEqual(tasks.reconcile(self.ticket)['action'], 'recovered')
        self.assertIn('since=1999-12-02T00:00:00Z', self.list_paths[-1])
        self.assertEqual(len(self.created), 1)

    def test_retry_new_repo_reuses_only_the_original_repository_and_exact_snapshot(self):
        self.options.update(create=True, include_changes=True, folder=str(self.root), digest='a' * 64)
        self.meta['created'] = True
        self.info['id'] = 123
        self.lose_reply()
        self.clear()
        self.prepare.reset_mock()
        self.info['id'] = 456
        with self.assertRaisesRegex(BridgeError, '原私库'):
            tasks.send(**self.options)
        self.info['id'] = 123
        self.meta.update(sha='b' * 40, created=False)
        with self.assertRaisesRegex(BridgeError, '原私库'):
            tasks.send(**self.options)
        self.meta['sha'] = 'c' * 40
        result = tasks.send(**self.options)
        self.assertEqual(result['action'], 'notify_once')
        for call in self.prepare.call_args_list:
            self.assertFalse(call.kwargs.get('create'))
            self.assertFalse(call.kwargs.get('folder'))
