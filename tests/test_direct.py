"""Exercise dispatch across separate CLI processes with a disposable home and fake gh."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / 'bin/dot-bridge'
DOT_URL = 'https://chatgpt.com/dots/demo~direct'
REPO = 'demo/private'
DEFAULT_REPO = 'demo/dot-bridge-tasks'
PROMPT = '补充测试\n检查 $HOME 和引号 " 是否原样保留'


class TemporaryBridge(unittest.TestCase):
    home_prefix = 'direct dispatch '

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=self.home_prefix)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.state = self.home / 'state'
        self.posts = self.home / 'posts.jsonl'
        self.creates = self.home / 'creates.jsonl'
        self.profile = self.state / 'profile.json'
        self.env = dict(HOME=str(self.home), DOT_BRIDGE_HOME=str(self.state), LOGIN='demo',
                        PATH=os.pathsep.join([str(self.home), str(Path(sys.executable).parent),
                                              '/usr/bin', '/bin']))
        self.mock_repo(REPO)
        self.mock_repo('demo/public', private=False, visibility='public')
        gh = self.home / 'gh'
        gh.write_text("""#!/bin/sh
case "$*" in
  "api --hostname github.com user --jq .login")
    if [ -f "$HOME/creates.jsonl" ] && [ -n "$AFTER_LOGIN" ]; then echo "$AFTER_LOGIN"
    else echo "$LOGIN"; fi ;;
  'api --hostname github.com user/repos?affiliation=owner&visibility=private&per_page=1 --jq if type == "array" then length else null end')
    echo query >> "$HOME/queries"
    [ "$PRIVATE_ROWS" != fail ] || exit 1
    echo "$PRIVATE_ROWS" ;;
  'api --hostname github.com user --jq [.login, .owned_private_repos] | @json')
    [ "$OWNER_COUNT" != fail ] || exit 1
    echo "$OWNER_COUNT" ;;
  "api --hostname github.com --method GET repos/demo/dot-bridge-tasks")
    echo probe >> "$HOME/probes"
    if [ -n "$PROBE_ERROR" ]; then echo "$PROBE_ERROR" >&2; exit 1; fi
    if [ -f "$HOME/$6.json" ]; then cat "$HOME/$6.json"
    else echo 'gh: Not Found (HTTP 404)' >&2; exit 1; fi ;;
  "api --hostname github.com --method POST user/repos --input -")
    cat >> "$HOME/creates.jsonl"
    echo >> "$HOME/creates.jsonl"
    [ "$LOST_RESPONSE" != before ] || exit 1
    echo '{"full_name":"demo/dot-bridge-tasks","private":true,"has_issues":true,"permissions":{"push":true}}' > "$HOME/repos/demo/dot-bridge-tasks.json"
    [ "$LOST_RESPONSE" != after ] || exit 1
    if [ -n "$POST_REPLY" ]; then echo "$POST_REPLY"; exit 0; fi
    cat "$HOME/repos/demo/dot-bridge-tasks.json" ;;
  "api --hostname github.com --method GET user") echo '{"login":"demo"}' ;;
  "api --hostname github.com --method GET repos/demo/private/git/ref/heads/main" | \
  "api --hostname github.com --method GET repos/demo/elsewhere/git/ref/heads/main")
    echo '{"object":{"sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}' ;;
  "api --hostname github.com --method GET repos/demo/private/issues?"*)
    echo list >> "$HOME/lists"
    if [ -n "$ISSUES" ]; then cat "$HOME/$ISSUES"; else echo '[]'; fi ;;
  "api --hostname github.com --method POST graphql --input -")
    cat > /dev/null
    if [ -n "$GRAPHQL" ]; then cat "$HOME/$GRAPHQL"; else echo 'offline' >&2; exit 1; fi ;;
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


class CombinedInstall(TemporaryBridge):
    home_prefix = 'combined-install-'

    def setUp(self):
        super().setUp()
        self.config = self.home / '.gemini/config/config.json'

    def settings(self):
        return {p.name: p.read_bytes() for p in self.config.parent.glob('*') if p.name != 'skills'}

    def install(self, *args, stdin=None, code=0):
        before = self.settings()
        command = [sys.executable, '-IB', ROOT / 'install.py', '--target', 'antigravity', *args]
        result = subprocess.run(command, cwd=self.home, env=self.env, text=True, timeout=15,
                                stdin=subprocess.DEVNULL if stdin is None else None,
                                input=stdin, capture_output=True)
        self.assertNotIn(DOT_URL, result.stdout + result.stderr)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertFalse((self.home / 'unexpected').exists())
        self.assertFalse(self.posts.exists())
        self.assertFalse((self.state / 'tasks').exists())
        self.assertEqual(self.settings(), before)
        if code:
            self.assertEqual(result.stdout, '')
            return result.stderr
        return json.loads(result.stdout)

    def test_ensure_installs_twice_creating_only_one_repo_without_rebinding(self):
        (self.home / 'repos/demo/private.json').unlink()
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]')
        args = ('--setup', '--ensure-repo')
        first = self.install(*args, stdin=DOT_URL + '\n')
        self.assertEqual(first, dict(login='demo', repo=DEFAULT_REPO, dot_configured=True))
        before = self.profile.read_bytes()
        self.assertEqual(json.loads(before)['dot_url'], DOT_URL)
        self.assertEqual(self.install(*args), dict(first, action='ready'))
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertEqual(json.loads(self.creates.read_text()),
                         dict(name='dot-bridge-tasks', private=True, auto_init=True, has_issues=True))
        self.assertEqual((self.home / 'queries').read_text().splitlines(), ['query'])

    def test_setup_existing_repo_preserves_binding_and_rejects_switch(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_bytes(b'{"userSettings":{"keep":true}}')
        self.mock_repo('demo/elsewhere')
        args = ('--setup', '--repo', REPO)
        first = self.install(*args, stdin=DOT_URL)
        self.assertEqual(first, dict(login='demo', repo=REPO, dot_configured=True))
        before = self.profile.read_bytes()
        self.assertEqual(self.install(*args), dict(first, action='ready'))
        self.assertEqual(self.install('--setup', '--ensure-repo'), dict(first, action='ready'))
        error = self.install('--setup', '--repo', 'demo/elsewhere', stdin=DOT_URL + '-new', code=1)
        self.assertIn('use-repo', error)
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertFalse((self.home / 'probes').exists())
        self.assertFalse((self.home / 'queries').exists())
        self.assertFalse(self.creates.exists())

    def test_legacy_dot_list_address_does_not_allow_switching_fixed_repo(self):
        self.mock_repo('demo/elsewhere')
        self.invoke('configure', '--repo', REPO, stdin=DOT_URL)
        cfg = json.loads(self.profile.read_text())
        cfg['dot_url'] = 'https://chatgpt.com/dots'
        self.profile.write_text(json.dumps(cfg))
        self.assertEqual(self.invoke('doctor')['setup']['fixed_repo'], REPO)
        self.assertIn('use-repo', self.install('--setup', '--repo', 'demo/elsewhere', stdin=DOT_URL, code=1))
        self.assertEqual(json.loads(self.profile.read_text()), cfg)
        self.assertEqual(self.install('--setup', '--ensure-repo', stdin=DOT_URL)['repo'], REPO)
        self.assertFalse(self.creates.exists())

    def test_setup_reuses_prior_dot_binding_and_requires_choice_for_another_repo(self):
        self.invoke('configure', stdin=DOT_URL)
        before = self.profile.read_bytes()
        self.env.update(PRIVATE_ROWS='1')
        self.assertIn('use-repo', self.install('--setup', '--ensure-repo', code=1))
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertEqual(self.install('--setup', '--repo', REPO)['repo'], REPO)
        self.assertEqual(json.loads(self.profile.read_bytes()), dict(json.loads(before), repo=REPO))
        self.assertFalse(self.creates.exists())

    def test_setup_rejects_conflicting_or_implicit_selection_before_installing(self):
        for args in (('--setup', '--repo', REPO, '--ensure-repo'), ('--repo', REPO), ('--ensure-repo',)):
            with self.subTest(args=args):
                self.install(*args, stdin=DOT_URL, code=2)
                self.assertFalse((self.config.parent / 'skills').exists())
                self.assertFalse(self.state.exists())
                self.assertFalse(self.creates.exists())


class DirectDispatch(TemporaryBridge):
    def fixed(self, *args, ok=True):
        result = subprocess.run([ROOT / 'bin/dot-fixed', *args], env=self.env,
                                cwd=self.home, input='ignored stdin', capture_output=True,
                                text=True, timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertFalse((self.home / 'unexpected').exists())
        if ok:
            return json.loads(result.stdout)
        self.assertNotIn(DOT_URL, result.stdout + result.stderr)
        self.assertEqual(result.stdout, '')

    def test_fixed_launcher_allows_only_readiness_or_one_literal_task(self):
        self.invoke('configure', stdin=DOT_URL)
        self.fixed(ok=False)
        self.fixed(PROMPT, ok=False)
        self.invoke('use-repo', REPO)
        before = self.profile.read_bytes()
        self.assertEqual(self.fixed(), dict(action='ready', repo=REPO, login='demo', dot_configured=True))
        for args in [('--help',), ('--new',), ('--ensure-repo',), ('--folder', '.'),
                     ('use-repo', 'demo/other'), ('dispatch', '--repo', 'demo/other'),
                     ('quick', 'default', PROMPT), ('',)]:
            self.fixed(*args, ok=False)
        self.assertFalse(self.posts.exists())
        self.assertFalse(self.creates.exists())
        self.assertFalse((self.state / 'tasks').exists())
        message = PROMPT + '\n$(touch unexpected) --new ; echo end'
        first = self.fixed(message)
        self.assertEqual(first['repo'], REPO)
        self.assertEqual(first['action'], 'notify_once')
        self.assertTrue(self.fixed(message)['replay'])
        self.assertTrue(self.invoke('quick', 'default', message)['replay'])
        body = json.loads(self.posts.read_text())['body']
        self.assertIn('$(touch unexpected) --new ; echo end', body)
        self.assertNotIn('ignored stdin', body)
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertFalse(self.creates.exists())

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
        self.assertIn('reconcile', self.invoke(*args, stdin=PROMPT, success=False))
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
        self.assertEqual({k: retry[k] for k in ('id', 'repo', 'issue_url', 'action', 'replay')},
                         dict(id=first['id'], repo=REPO, issue_url=first['issue_url'],
                              action='check_existing', replay=True))
        self.assertNotIn('dot_url', retry)
        self.assertNotIn('handoff', retry)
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
        self.assertEqual({k: retry[k] for k in ('id', 'repo', 'issue_url', 'action', 'replay')},
                         dict(id=first['id'], repo=REPO, issue_url=first['issue_url'],
                              action='check_existing', replay=True))
        self.assertNotIn('dot_url', retry)
        self.assertNotIn('handoff', retry)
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
        self.assertFalse(self.creates.exists())
        self.assertFalse((self.home / 'probes').exists())

    def test_ensure_creates_once_across_concurrent_configurations_and_reuses_binding(self):
        from concurrent.futures import ThreadPoolExecutor
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]')
        with ThreadPoolExecutor(max_workers=3) as pool:
            attempts = [pool.submit(self.invoke, 'configure', '--ensure-repo', stdin=DOT_URL + '\n')
                        for _ in range(3)]
            for job in attempts:
                self.assertEqual(job.result(), dict(login='demo', dot_configured=True, repo=DEFAULT_REPO))
        before = self.profile.read_bytes()
        self.assertEqual(self.invoke('ensure-repo')['repo'], DEFAULT_REPO)
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertEqual(json.loads(before)['dot_url'], DOT_URL)
        self.assertEqual(json.loads(self.creates.read_text()),
                         dict(name='dot-bridge-tasks', private=True, auto_init=True, has_issues=True))
        self.assertEqual((self.home / 'queries').read_text().splitlines(), ['query'])
        self.assertFalse(list(self.state.glob('*.pending')))
        self.assertFalse(self.posts.exists())

    def test_ensure_existing_binding_creates_without_changing_channel(self):
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]')
        self.invoke('configure', stdin=DOT_URL)
        before = json.loads(self.profile.read_text())
        self.assertEqual(self.invoke('ensure-repo')['repo'], DEFAULT_REPO)
        self.assertEqual(json.loads(self.profile.read_text()), dict(before, repo=DEFAULT_REPO))
        self.assertFalse(self.posts.exists())

    def test_ensure_preserves_fixed_repo_even_if_unavailable(self):
        self.mock_repo(DEFAULT_REPO)
        self.invoke('configure', '--repo', REPO, stdin=DOT_URL)
        before = self.profile.read_bytes()
        inode = self.profile.stat().st_ino
        self.assertEqual(self.invoke('ensure-repo')['repo'], REPO)
        self.assertEqual(self.profile.stat().st_ino, inode)
        self.mock_repo(REPO, has_issues=False)
        self.invoke('configure', '--ensure-repo', stdin=DOT_URL + '-new', success=False)
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertFalse((self.home / 'probes').exists())
        self.assertFalse((self.home / 'queries').exists())
        self.assertFalse(self.creates.exists())
        self.assertFalse(self.posts.exists())

    def test_ensure_only_reuses_eligible_dedicated_repo(self):
        for change in (dict(private=False), dict(visibility='public'), dict(permissions={'push': False}),
                       dict(archived=True), dict(disabled=True), dict(has_issues=False),
                       dict(full_name='other/dot-bridge-tasks')):
            with self.subTest(change=change):
                self.mock_repo(DEFAULT_REPO, **change)
                self.invoke('configure', '--ensure-repo', stdin=DOT_URL, success=False)
                self.assertFalse(self.profile.exists())
        self.mock_repo(DEFAULT_REPO)
        self.assertEqual(self.invoke('configure', '--ensure-repo', stdin=DOT_URL)['repo'], DEFAULT_REPO)
        self.assertFalse((self.home / 'queries').exists())
        self.assertFalse(self.creates.exists())
        self.assertFalse(self.posts.exists())

    def test_ensure_other_private_repos_require_explicit_choice(self):
        self.env.update(PRIVATE_ROWS='1', OWNER_COUNT='fail')
        message = self.invoke('configure', '--ensure-repo', stdin=DOT_URL, success=False)
        self.assertIn('configure --repo', message)
        self.assertFalse(self.profile.exists())
        self.invoke('configure', stdin=DOT_URL)
        before = self.profile.read_bytes()
        self.assertIn('use-repo', self.invoke('ensure-repo', success=False))
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertFalse(self.creates.exists())
        self.assertFalse(self.posts.exists())

    def test_ensure_uncertain_results_and_account_changes_never_authorize_creation(self):
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]')
        for error in ('gh: Forbidden (HTTP 403)', 'network timeout', 'HTTP 404 (HTTP 500)'):
            self.env['PROBE_ERROR'] = error
            self.invoke('configure', '--ensure-repo', stdin=DOT_URL, success=False)
        self.assertFalse((self.home / 'queries').exists())
        del self.env['PROBE_ERROR']
        for rows, owner in [('fail', '["demo",0]'), ('', '["demo",0]'), ('null', '["demo",0]'),
                            ('0', 'fail'), ('0', ''), ('0', '["demo",null]'), ('0', '["demo",false]'),
                            ('0', '["demo",1]'), ('0', '["another",0]')]:
            with self.subTest(rows=rows, owner=owner):
                self.env.update(PRIVATE_ROWS=rows, OWNER_COUNT=owner)
                self.invoke('configure', '--ensure-repo', stdin=DOT_URL, success=False)
                self.assertFalse(self.profile.exists())
                self.assertFalse(self.creates.exists())
                self.assertFalse(self.posts.exists())

    def test_ensure_after_unconfirmed_creation_recovers_only_the_same_repo(self):
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]', LOST_RESPONSE='after')
        self.assertIn('未确认', self.invoke('configure', '--ensure-repo', stdin=DOT_URL, success=False))
        self.assertFalse(self.profile.exists())
        self.assertEqual(self.invoke('configure', '--ensure-repo', stdin=DOT_URL)['repo'], DEFAULT_REPO)
        self.assertEqual(len(self.creates.read_text().splitlines()), 1)
        self.assertFalse(list(self.state.glob('*.pending')))
        self.assertFalse(self.posts.exists())

    def test_ensure_missing_repo_after_uncertain_post_blocks_retry_and_account_switch(self):
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]', LOST_RESPONSE='before')
        for login in ('demo', 'demo', 'another'):
            self.env['LOGIN'] = login
            self.invoke('configure', '--ensure-repo', stdin=DOT_URL, success=False)
        self.assertFalse(self.profile.exists())
        self.assertEqual(len(self.creates.read_text().splitlines()), 1)
        self.assertFalse(self.posts.exists())

    def test_ensure_account_change_after_post_prevents_binding(self):
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]', AFTER_LOGIN='another')
        self.assertIn('账号', self.invoke('configure', '--ensure-repo', stdin=DOT_URL, success=False))
        self.assertFalse(self.profile.exists())
        self.assertEqual(len(self.creates.read_text().splitlines()), 1)
        self.assertFalse(self.posts.exists())

    def test_ensure_unexpected_creation_reply_preserves_dot_binding(self):
        self.env.update(PRIVATE_ROWS='0', OWNER_COUNT='["demo",0]',
                        POST_REPLY='{"full_name":"another/dot-bridge-tasks","private":true}')
        self.invoke('configure', stdin=DOT_URL)
        before = self.profile.read_bytes()
        self.invoke('configure', '--ensure-repo', stdin=DOT_URL + '-new', success=False)
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertEqual(len(self.creates.read_text().splitlines()), 1)
        self.assertFalse(self.posts.exists())

    def test_ensure_requires_explicit_mode_and_valid_binding(self):
        self.invoke('ensure-repo', success=False)
        self.invoke('configure', '--ensure-repo', stdin='https://chatgpt.com/dots', success=False)
        self.invoke('configure', '--ensure-repo', '--dot-url', DOT_URL, success=False)
        for args in [('--repo', REPO, '--ensure-repo'), ('--ensure',)]:
            result = subprocess.run([COMMAND, 'configure', *args], env=self.env, cwd=self.home,
                                    text=True, input=DOT_URL, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.home / 'probes').exists())
        self.assertFalse(self.profile.exists())
        self.assertFalse(self.creates.exists())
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

    def test_quick_default_without_prompt_only_checks_fixed_repo(self):
        self.invoke('quick', 'default', stdin=PROMPT, success=False)
        self.assertFalse(self.state.exists())
        self.invoke('configure', stdin=DOT_URL)
        self.invoke('quick', 'default', stdin=PROMPT, success=False)
        self.invoke('use-repo', REPO)
        before = self.profile.read_bytes()
        self.assertEqual(self.invoke('quick', 'default', stdin=PROMPT),
                         dict(action='ready', login='demo', repo=REPO, dot_configured=True))
        self.invoke('quick', 'default', '', stdin=PROMPT, success=False)
        self.invoke('quick', REPO, stdin=PROMPT, success=False)
        self.env['LOGIN'] = 'another'
        self.invoke('quick', 'default', stdin=PROMPT, success=False)
        self.env['LOGIN'] = 'demo'
        for change in (dict(private=False), dict(permissions={'push': False}), dict(has_issues=False)):
            self.mock_repo(REPO, **change)
            self.invoke('quick', 'default', stdin=PROMPT, success=False)
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertFalse((self.state / 'tasks').exists())
        self.assertFalse(self.posts.exists())
        self.assertFalse(self.creates.exists())

    def test_quick_named_repo_requires_exactly_two_positional_arguments(self):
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
