"""Exercise dispatch across separate CLI processes with a disposable home and fake gh."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


COMMAND = Path(__file__).resolve().parents[1] / 'bin/dot-bridge'
DOT_URL = 'https://chatgpt.com/dots/demo~direct'
REPO = 'demo/private'
PROMPT = '补充测试\n检查 $HOME 和引号 " 是否原样保留'


class DirectDispatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='direct dispatch ')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.state = self.home / 'state'
        self.posts = self.home / 'posts.jsonl'
        self.env = dict(HOME=str(self.home), DOT_BRIDGE_HOME=str(self.state), LOGIN='demo',
                        PATH=os.pathsep.join([str(self.home), str(Path(sys.executable).parent),
                                              '/usr/bin', '/bin']))
        self.mock_repo(REPO)
        self.mock_repo('demo/public', private=False, visibility='public')
        gh = self.home / 'gh'
        gh.write_text("""#!/bin/sh
case "$*" in
  "api --hostname github.com user --jq .login") echo "$LOGIN" ;;
  "api --hostname github.com --method GET user") echo '{"login":"demo"}' ;;
  "api --hostname github.com --method GET repos/demo/private/git/ref/heads/main" | \
  "api --hostname github.com --method GET repos/demo/elsewhere/git/ref/heads/main")
    echo '{"object":{"sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}' ;;
  "api --hostname github.com --method GET repos/"*)
    cat "$HOME/$6.json" || { echo "$*" >> "$HOME/unexpected"; exit 1; } ;;
  "api --hostname github.com --method POST repos/demo/private/issues --input -")
    cat >> "$HOME/posts.jsonl"
    echo >> "$HOME/posts.jsonl"
    echo '{"number":42,"user":{"login":"demo"}}' ;;
  *) echo "$*" >> "$HOME/unexpected"; exit 1 ;;
esac
""")
        gh.chmod(0o755)

    def mock_repo(self, repo, **changes):
        info = dict(full_name=repo, private=True, has_issues=True, archived=False,
                    permissions={'push': True})
        info.update(changes)
        path = self.home / 'repos' / (repo + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(info))

    def invoke(self, *args, stdin='', success=True):
        proc = subprocess.run([COMMAND, *args], env=self.env, cwd=self.home, text=True,
                              input=stdin, capture_output=True, timeout=15)
        unexpected = self.home / 'unexpected'
        if unexpected.exists():
            self.fail(unexpected.read_text())
        self.assertEqual(proc.returncode, 0 if success else 1, proc.stderr)
        if success:
            return json.loads(proc.stdout)
        self.assertEqual(proc.stdout, '')
        self.assertNotIn(DOT_URL, proc.stderr)
        self.assertIn('Dot Bridge', proc.stderr)
        return proc.stderr

    def test_stdin_notifies_once_and_replay_omits_delivery_details(self):
        self.invoke('configure', stdin=DOT_URL)
        args = ('dispatch', '--repo', REPO)
        first = self.invoke(*args, stdin=PROMPT)
        self.assertEqual(first['action'], 'notify_once')
        self.assertIs(first['replay'], False)
        self.assertEqual(first['repo'], REPO)
        self.assertEqual(first['dot_url'], DOT_URL)
        self.assertEqual(first['issue_url'], 'https://github.com/demo/private/issues/42')
        self.assertIn(first['id'], first['handoff'])
        self.assertIn(first['issue_url'], first['handoff'])

        retry = self.invoke(*args, stdin=PROMPT)
        self.assertEqual(retry['action'], 'check_existing')
        self.assertIs(retry['replay'], True)
        for key in ('id', 'issue_url'):
            self.assertEqual(retry[key], first[key])
        for key in ('dot_url', 'handoff'):
            self.assertNotIn(key, retry)
        self.assertNotIn(DOT_URL, json.dumps(retry))

        issue, = [json.loads(line) for line in self.posts.read_text().splitlines()]
        for line in PROMPT.splitlines():
            self.assertIn('    ' + line, issue['body'])
        ticket = self.state / 'tasks' / (first['id'] + '.json')
        for record in (json.loads(ticket.read_text()), issue):
            self.assertNotIn('dot_url', record)
            self.assertNotIn(DOT_URL, json.dumps(record))

    def test_same_request_id_rejects_changed_body_even_with_same_title(self):
        self.invoke('configure', stdin=DOT_URL)
        args = ('dispatch', '--repo', REPO, '--request-id', 'abcdef012345',
                '--title', '补充测试', '--prompt')
        first = self.invoke(*args, PROMPT)
        self.assertEqual(first['id'], 'abcdef012345')
        self.invoke(*args, PROMPT + '\n另加集成测试', success=False)
        self.assertIs(self.invoke(*args, PROMPT)['replay'], True)
        self.assertEqual(len(self.posts.read_text().splitlines()), 1)

    def test_missing_binding_changed_account_and_public_repo_block_dispatch(self):
        args = ('dispatch', '--repo')
        self.assertIn('configure', self.invoke(*args, REPO, stdin=PROMPT, success=False))
        self.invoke('configure', stdin=DOT_URL)
        self.env['LOGIN'] = 'another'
        self.assertIn('账号', self.invoke(*args, REPO, stdin=PROMPT, success=False))
        self.env['LOGIN'] = 'demo'
        self.assertIn('私有仓库', self.invoke(*args, 'demo/public', stdin=PROMPT, success=False))
        self.assertFalse(self.posts.exists())
        self.assertFalse(list((self.state / 'tasks').glob('*.json')))

    def test_concurrent_dispatch_has_one_delivery_and_one_post(self):
        from concurrent.futures import ThreadPoolExecutor
        self.invoke('configure', stdin=DOT_URL)
        with ThreadPoolExecutor(max_workers=3) as pool:
            requests = [pool.submit(self.invoke, 'dispatch', '--repo', REPO, stdin=PROMPT)
                        for _ in range(3)]
            replies = [job.result() for job in requests]
        self.assertCountEqual([r['action'] for r in replies],
                              ['notify_once', 'check_existing', 'check_existing'])
        self.assertEqual(len({r['id'] for r in replies}), 1)
        self.assertEqual(len(self.posts.read_text().splitlines()), 1)

    def test_lost_post_response_blocks_automatic_retry(self):
        self.invoke('configure', stdin=DOT_URL)
        gh = self.home / 'gh'
        gh.write_text(gh.read_text().replace('echo \'{"number":42,"user":{"login":"demo"}}\'', 'exit 1'))
        args = ('dispatch', '--repo', REPO)
        self.assertIn('未确认', self.invoke(*args, stdin=PROMPT, success=False))
        self.assertIn('状态未知', self.invoke(*args, stdin=PROMPT, success=False))
        self.assertEqual(len(self.posts.read_text().splitlines()), 1)

    def test_private_dot_url_never_forwarded_as_user_input(self):
        self.invoke('configure', stdin=DOT_URL)
        args = ('dispatch', '--repo', REPO)
        for title, body in [(DOT_URL, PROMPT), ('test', PROMPT + '\n' + DOT_URL)]:
            self.assertIn('个人 Dot', self.invoke(*args, '--title', title, stdin=body, success=False))
        self.assertFalse(self.posts.exists())

    def test_quick_posts_literal_prompt_once_across_both_commands(self):
        self.invoke('configure', stdin=DOT_URL)
        prompt = PROMPT + "\n$(touch expanded) ; echo 'hello' | cat > redirected"
        first = self.invoke('quick', REPO, prompt)
        self.assertEqual(first['action'], 'notify_once')
        self.assertIs(first['replay'], False)
        self.assertEqual(first['repo'], REPO)
        self.assertEqual(first['dot_url'], DOT_URL)
        self.assertEqual(first['issue_url'], 'https://github.com/demo/private/issues/42')
        self.assertIn(first['id'], first['handoff'])
        self.assertIn(first['issue_url'], first['handoff'])

        retry = self.invoke('dispatch', '--repo', REPO, '--prompt', prompt)
        self.assertEqual(retry, self.invoke('quick', REPO, prompt))
        self.assertEqual(retry, dict(id=first['id'], repo=REPO, issue_url=first['issue_url'],
                                     action='check_existing', replay=True))
        issue, = [json.loads(line) for line in self.posts.read_text().splitlines()]
        self.assertIn('\n'.join('    ' + line for line in prompt.splitlines()), issue['body'])
        for name in ('expanded', 'redirected'):
            self.assertFalse((self.home / name).exists())

    def test_quick_treats_file_reference_as_literal_text(self):
        self.invoke('configure', stdin=DOT_URL)
        (self.home / 'instructions.txt').write_text('private file contents')
        self.invoke('quick', REPO, '@instructions.txt', stdin='unrelated stdin')
        issue = json.loads(self.posts.read_text())
        self.assertIn('    @instructions.txt', issue['body'])
        self.assertNotIn('private file contents', self.posts.read_text())
        self.assertNotIn('unrelated stdin', self.posts.read_text())

    def test_quick_requires_binding_matching_login_and_own_writable_private_repo(self):
        self.assertIn('configure', self.invoke('quick', REPO, PROMPT, success=False))
        self.invoke('configure', stdin=DOT_URL)
        self.env['LOGIN'] = 'another'
        self.assertIn('账号', self.invoke('quick', REPO, PROMPT, success=False))
        self.env['LOGIN'] = 'demo'
        self.invoke('quick', 'another/private', PROMPT, success=False)
        self.assertIn('私有仓库', self.invoke('quick', 'demo/public', PROMPT, success=False))
        self.mock_repo(REPO, permissions={'push': False})
        self.invoke('quick', REPO, PROMPT, success=False)
        self.assertFalse(self.posts.exists())
        self.assertFalse(list((self.state / 'tasks').glob('*.json')))

    def test_use_repo_makes_default_and_explicit_quick_share_one_issue(self):
        self.invoke('configure', stdin=DOT_URL)
        bound = self.invoke('use-repo', REPO)
        self.assertEqual(bound['repo'], REPO)
        self.assertNotIn(DOT_URL, json.dumps(bound))
        first = self.invoke('quick', 'default', PROMPT)
        self.assertEqual(first['repo'], REPO)
        self.assertEqual(first['dot_url'], DOT_URL)
        self.assertEqual(first['action'], 'notify_once')
        retry = self.invoke('quick', REPO, PROMPT)
        self.assertEqual(retry, dict(id=first['id'], repo=REPO, issue_url=first['issue_url'],
                                     action='check_existing', replay=True))
        self.assertEqual(len(self.posts.read_text().splitlines()), 1)

    def test_configure_repo_binds_stdin_url_and_default_dispatch_together(self):
        self.invoke('configure', '--repo', REPO, stdin=DOT_URL + '\n')
        first = self.invoke('dispatch', stdin=PROMPT)
        self.assertEqual(first['repo'], REPO)
        self.assertEqual(first['dot_url'], DOT_URL)
        self.assertEqual(first['action'], 'notify_once')
        retry = self.invoke('quick', 'default', PROMPT)
        self.assertEqual(retry['id'], first['id'])
        self.assertIs(retry['replay'], True)
        self.assertEqual(len(self.posts.read_text().splitlines()), 1)

    def test_default_without_a_repo_never_creates_one(self):
        self.invoke('configure', stdin=DOT_URL)
        self.invoke('quick', 'default', PROMPT, success=False)
        self.assertFalse(self.posts.exists())

    def test_use_repo_checks_account_ownership_and_repo_settings(self):
        self.invoke('use-repo', REPO, success=False)
        self.invoke('configure', stdin=DOT_URL)
        profile = self.state / 'profile.json'
        before = profile.read_bytes()
        self.mock_repo('another/private')
        self.mock_repo('demo/readonly', permissions={'push': False})
        self.mock_repo('demo/archived', archived=True)
        self.mock_repo('demo/disabled', disabled=True)
        self.mock_repo('demo/no-issues', has_issues=False)
        for repo in ('another/private', 'demo/public', 'demo/readonly', 'demo/archived',
                     'demo/disabled', 'demo/no-issues'):
            with self.subTest(repo=repo):
                self.invoke('use-repo', repo, success=False)
                self.assertEqual(profile.read_bytes(), before)
        self.env['LOGIN'] = 'another'
        self.invoke('use-repo', 'another/private', success=False)
        self.assertEqual(profile.read_bytes(), before)
        self.assertFalse(self.posts.exists())

    def test_failed_configure_preserves_previous_repo_and_dot_url(self):
        self.mock_repo('demo/elsewhere')
        self.invoke('configure', '--repo', REPO, stdin=DOT_URL)
        profile = self.state / 'profile.json'
        before = profile.read_bytes()
        self.invoke('configure', '--repo', 'demo/public', stdin=DOT_URL + '-other', success=False)
        self.assertEqual(profile.read_bytes(), before)
        self.invoke('configure', '--repo', 'demo/elsewhere', stdin='https://chatgpt.com/dots', success=False)
        self.assertEqual(profile.read_bytes(), before)

    def test_bound_repo_blocks_creation_and_other_repos_before_writing(self):
        self.mock_repo('demo/elsewhere')
        self.invoke('configure', '--repo', REPO, stdin=DOT_URL)
        for args in [('dispatch', '--new', '--repo', 'foo'),
                     ('dispatch', '--new', '--repo', REPO),
                     ('dispatch', '--repo', 'demo/elsewhere'),
                     ('send', '--repo', 'demo/elsewhere'),
                     ('quick', 'demo/elsewhere', PROMPT)]:
            with self.subTest(args=args):
                self.invoke(*args, stdin=PROMPT, success=False)
                self.assertFalse(self.posts.exists())
                self.assertFalse(list((self.state / 'tasks').glob('*.json')))

    def test_quick_requires_exactly_two_positional_arguments(self):
        self.invoke('configure', stdin=DOT_URL)
        for args in [(), (REPO,), (REPO, PROMPT, 'extra'), (REPO, PROMPT, '--new'),
                     (REPO, PROMPT, '--folder', '.'), (REPO, PROMPT, '--request-id', 'abcdef012345')]:
            with self.subTest(args=args):
                proc = subprocess.run([COMMAND, 'quick', *args], env=self.env, cwd=self.home,
                                      text=True, input=PROMPT, capture_output=True, timeout=15)
                self.assertIn(proc.returncode, (1, 2), proc.stderr)
                self.assertEqual(proc.stdout, '')
                self.assertNotIn(DOT_URL, proc.stderr)
                self.assertFalse((self.home / 'unexpected').exists())
                self.assertFalse(self.posts.exists())
