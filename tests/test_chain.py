"""Repeated dispatch with closed tickets. Use real state checks and fake GitHub responses."""
from unittest.mock import patch

from dotbridge import review, tasks
from dotbridge.common import BridgeError

if __package__:
    from .test_dispatch import Fixture
else:
    from test_dispatch import Fixture


class ClosedChain(Fixture):
    def setUp(self):
        status = review.status
        super().setUp()
        self.live.side_effect = status
        self.projects = {}
        self.batches = []
        self.single = []
        self.compare_calls = []
        self.batch_error = None
        self.offline = False
        self.bad_lineage = set()
        stub = patch.object(review, 'api', side_effect=self.graphql)
        stub.start()
        self.addCleanup(stub.stop)

    def graphql(self, path, method='GET', data=None):
        if method == 'GET' and '/compare/' in path:
            self.compare_calls.append(path)
            head = path.split('...')[1].split('?')[0]
            common = '0' * 40 if head in self.bad_lineage else self.meta['sha']
            return dict(status='diverged' if head in self.bad_lineage else 'ahead',
                        merge_base_commit=dict(sha=common), files=[dict(filename='a')])
        self.assertEqual((path, method), ('graphql', 'POST'))
        variables = data['variables']
        response = {'viewer': {'login': 'User'}}
        if 'branch' in variables:
            self.single.append(variables['branch'])
            if self.offline:
                raise BridgeError('offline')
            response['repository'] = self.projects[variables['branch']]
        else:
            names = [v for k, v in variables.items() if k.startswith('b')]
            self.batches.append(len(names))
            if self.batch_error:
                return self.batch_error
            for n in range(len(names)):
                branch = variables['b' + str(n)]
                response['t' + str(n)] = self.projects[branch]
        return {'data': response}

    def dispatch(self, **kwargs):
        return tasks.send(repo='User/private', prompt='Review again', direct=True, **kwargs)

    def history(self, count, *, pr=False, verified=True):
        original = self.dispatch()['id']
        first = tasks.get_task(original)
        ticket = original
        for index in range(count):
            branch = 'dot/' + ticket
            task = dict(first, id=ticket, branch=branch, issue=index + 1)
            project = dict(nameWithOwner=task['repo'], isPrivate=True,
                           issue=dict(number=task['issue'], state='CLOSED', comments={'nodes': []}),
                           base={'target': {'oid': task['sha']}}, head=None,
                           pullRequests={'nodes': [], 'pageInfo': {'hasNextPage': False}})
            if pr:
                head = f'{index + 1:040x}'
                project['head'] = {'target': {'oid': head}}
                project['pullRequests']['nodes'].append(dict(
                    number=1000 + index, state='CLOSED', headRefName=branch,
                    headRefOid=head, baseRefName='main', baseRefOid=task['sha'], changedFiles=1,
                    headRepository={'nameWithOwner': task['repo']}))
            self.projects[branch] = project
            info = review.status(task) if verified else dict(state='closed')
            tasks._save_status(task, info, verified=verified)
            ticket = tasks.fingerprint(task['request_hash'], ticket)[:12]
        self.single.clear()
        self.compare_calls.clear()
        return list(self.projects)

    def test_twenty_four_closed_issues_need_one_read(self):
        self.history(24)
        self.assertEqual(self.dispatch()['action'], 'notify_once')
        self.assertEqual((self.batches, self.single, self.compare_calls), ([24], [], []))
        self.assertEqual(len(self.created), 2)

    def test_closed_prs_across_batches_accept_main_advancing_and_deleted_refs(self):
        self.history(52, pr=True)
        for project in self.projects.values():
            project.update(base={'target': {'oid': 'a' * 40}}, head=None)
        self.assertEqual(self.dispatch()['action'], 'notify_once')
        self.assertEqual((self.batches, self.single, self.compare_calls), ([25, 25, 2], [], []))

    def test_same_base_advancement_needs_one_shared_ancestry_check(self):
        self.history(24)
        for project in self.projects.values():
            project['base']['target']['oid'] = 'a' * 40
        self.assertEqual(self.dispatch()['action'], 'notify_once')
        self.assertEqual((self.batches, self.single, len(self.compare_calls)), ([24], [], 1))

    def test_rewritten_base_or_new_unrelated_head_cannot_release_closed_issue(self):
        branch = self.history(3)[1]
        target = 'a' * 40
        self.bad_lineage.add(target)
        ticket = branch.split('/')[1]
        original = tasks.get_task(ticket)
        for ref in ('base', 'head'):
            with self.subTest(ref=ref), patch.dict(self.projects[branch], {ref: {'target': {'oid': target}}}):
                tasks.save(tasks.TASKS/(ticket + '.json'), original)
                result = self.dispatch()
                self.assertEqual((result['action'], result['id']), ('check_existing', ticket))
                self.assertEqual(len(self.created), 1)

    def test_old_format_still_rechecks_closed_issues_in_one_batch(self):
        for branch in self.history(3):
            ticket = branch.split('/')[1]
            saved = tasks.get_task(ticket)
            saved.pop('base_sha', None)
            saved.pop('issue_state', None)
            tasks.save(tasks.TASKS/(ticket + '.json'), saved)
        self.assertEqual(self.dispatch()['action'], 'notify_once')
        self.assertEqual((self.batches, self.single), ([3], []))

    def test_closed_pr_with_reopened_issue_or_an_older_open_pr_stays_blocked(self):
        branch = self.history(3, pr=True)[1]
        project = self.projects[branch]
        older = dict(project['pullRequests']['nodes'][0], state='OPEN', number=99)
        with patch.dict(project['issue'], state='OPEN'):
            self.assertEqual(self.dispatch()['action'], 'check_existing')
        project['pullRequests']['nodes'].append(older)
        self.assertEqual(self.dispatch()['action'], 'check_existing')
        self.assertEqual(len(self.created), 1)

    def test_reopened_issue_in_second_batch_stops_redispatch(self):
        branch = self.history(43)[32]
        self.projects[branch]['issue']['state'] = 'OPEN'
        result = self.dispatch()
        self.assertEqual((result['action'], 'dot/' + result['id']), ('check_existing', branch))
        self.assertEqual(self.batches, [25, 18])
        self.assertLessEqual(len(self.single), 1)
        self.assertEqual(len(self.created), 1)

    def test_reopened_pr_retarget_and_rewritten_lineage_never_unlock_a_new_ticket(self):
        branch = self.history(5, pr=True)[3]
        pr = self.projects[branch]['pullRequests']['nodes'][0]
        changed = 'f' * 40
        self.bad_lineage.add(changed)
        ticket = branch.split('/')[1]
        original = tasks.get_task(ticket)
        for update in (dict(state='OPEN'), dict(baseRefName='other'), dict(headRefOid=changed)):
            with self.subTest(update=update), patch.dict(pr, update):
                tasks.save(tasks.TASKS/(ticket + '.json'), original)
                result = self.dispatch()
                self.assertEqual((result['action'], result['id']), ('check_existing', ticket))
                self.assertEqual(len(self.created), 1)

    def test_unverified_terminal_state_still_needs_full_review(self):
        branch = self.history(1, pr=True, verified=False)[0]
        pr = self.projects[branch]['pullRequests']['nodes'][0]
        self.bad_lineage.add(pr['headRefOid'])
        self.assertEqual(self.dispatch()['state'], 'changed')
        self.assertEqual(self.single, [branch])
        self.assertEqual(len(self.created), 1)

    def test_only_changed_records_are_rechecked(self):
        branch = self.history(12, pr=True)[1]
        self.projects[branch]['pullRequests']['nodes'][0]['number'] += 500
        self.assertEqual(self.dispatch()['action'], 'notify_once')
        self.assertEqual(self.single, [branch])
        self.assertEqual(self.batches, [12])

    def test_missing_data_wrong_account_and_graphql_failure_stop_dispatch(self):
        self.history(5)
        for response in ({'errors': [{'message': 'offline'}]},
                         {'data': {'viewer': {'login': 'Other'}}},
                         {'data': {'viewer': {'login': 'User'}}}):
            with self.subTest(response=response):
                self.batch_error = response
                self.assertEqual(self.dispatch()['state'], 'unknown')
                self.assertEqual(len(self.created), 1)
        self.assertEqual(self.single, [])

    def test_no_longer_private_or_incomplete_data_never_releases_a_closed_chain(self):
        branch = self.history(4)[2]
        for update in (dict(isPrivate=False), dict(issue=None), dict(nameWithOwner='User/other'),
                       dict(issue=dict(number=99999, state='CLOSED'))):
            with self.subTest(update=update), patch.dict(self.projects[branch], update):
                self.assertEqual(self.dispatch()['action'], 'check_existing')
                self.assertEqual(len(self.created), 1)

    def test_unreachable_recheck_of_changed_ticket_is_not_a_terminal_state(self):
        branch = self.history(5, pr=True)[4]
        self.projects[branch]['pullRequests']['nodes'][0]['number'] += 500
        self.offline = True
        self.assertEqual(self.dispatch()['state'], 'unknown')
        self.assertEqual(self.single, [branch])
        self.assertEqual(len(self.created), 1)

    def test_explicit_new_request_does_not_need_historical_verification(self):
        self.history(10)
        self.assertEqual(self.dispatch(fresh=True)['action'], 'notify_once')
        self.assertEqual((self.batches, self.single), ([], []))
