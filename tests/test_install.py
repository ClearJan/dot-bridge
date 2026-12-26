"""Exercise the CLI and installer with an isolated home and no network."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest import TestCase

import install
from dotbridge import __version__


PREVIOUS = {
    'SKILL.md', 'agents/openai.yaml', 'bin/dot-bridge',
    'dotbridge/__init__.py', 'dotbridge/cli.py', 'dotbridge/common.py',
    'dotbridge/repos.py', 'dotbridge/review.py', 'dotbridge/tasks.py',
}
WITH_FIXED = PREVIOUS | {'bin/dot-fixed'}
REFERENCES = {f'references/{name}.md' for name in ('setup', 'recovery', 'projects', 'review')}
WITH_REFERENCES = WITH_FIXED | REFERENCES
RUNTIME = WITH_REFERENCES | {'LICENSE'}
FIRST = PREVIOUS | {'web/index.html', 'dotbridge/server.py'}
SECOND = FIRST | {'install.py', 'github-login.command', 'dotbridge/onboarding.py'}


class SkillInstall(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.codex = self.home / '.agents/skills/dot'
        self.antigravity = self.home / '.gemini/config/skills/dot'

    def run_installer(self, script, *options):
        return subprocess.run([sys.executable, '-IB', script, *options], cwd=self.home,
                              capture_output=True, check=True, env=dict(os.environ, HOME=str(self.home)))

    def assert_runtime(self, root):
        files = {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}
        self.assertEqual(files, RUNTIME | {str(install.MANIFEST)})
        self.assertTrue(os.access(root / 'bin/dot-bridge', os.X_OK))
        self.assertTrue(os.access(root / 'bin/dot-fixed', os.X_OK))
        self.assertEqual(set(json.loads((root / install.MANIFEST).read_text())), RUNTIME)

    def test_targeted_install_and_reinstall(self):
        self.assertEqual(install.status(self.home), {'codex': 'missing', 'antigravity': 'missing'})
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(install.install(self.home, 'codex'), [self.codex])
        self.assertFalse((self.home / '.gemini').exists())
        self.assertEqual(install.status(self.home), {'codex': 'installed', 'antigravity': 'missing'})
        self.assert_runtime(self.codex)
        result = self.run_installer(install.ROOT / 'install.py', '--target', 'antigravity')
        self.assertEqual(result.stdout, b'')
        self.assertEqual(install.status(self.home), {'codex': 'installed', 'antigravity': 'installed'})
        self.assert_runtime(self.antigravity)
        help_text = subprocess.run([self.antigravity / 'bin/dot-bridge', '--help'], cwd=self.home,
                                   env=dict(os.environ, HOME=str(self.home)), capture_output=True,
                                   check=True).stdout
        self.assertIn(b'doctor', help_text)
        inode = (self.codex / 'SKILL.md').stat().st_ino
        self.assertEqual(install.install(self.home), [self.codex, self.antigravity])
        self.assertEqual((self.codex / 'SKILL.md').stat().st_ino, inode)

    def test_quick_prefix_is_literal_and_does_not_write_grants(self):
        directory = Path('/home/demo') / install.TARGETS['antigravity']
        self.assertEqual(install.quick_prefix(directory),
                         '/home/demo/.gemini/config/skills/dot/bin/dot-fixed')
        for name in ('relative', '/home/a b', '/home/a*', '/home/a$(x)',
                     '/home/a\n', '/home/../guest', '/home/a|b', '/home/a;'):
            self.assertIsNone(install.quick_prefix(Path(name) / install.TARGETS['antigravity']))
        config = self.home / '.gemini/config/config.json'
        config.parent.mkdir(parents=True)
        config.write_text('{"userSettings":{"keep":true}}')
        gh = self.home / 'gh'
        gh.write_text('#!/bin/sh\necho demo\n')
        gh.chmod(0o755)
        env = dict(HOME=str(self.home), DOT_BRIDGE_HOME=str(self.home / 'state'),
                   PATH=os.pathsep.join([str(self.home), str(Path(sys.executable).parent), '/usr/bin', '/bin']))
        result = subprocess.run([sys.executable, '-IB', install.ROOT / 'install.py',
                                 '--target', 'antigravity', '--setup'], cwd=self.home, env=env,
                                text=True, capture_output=True, check=True, timeout=15)
        self.assertEqual(result.stderr.splitlines()[-1].split()[-1], str(self.antigravity / 'bin/dot-fixed'))
        self.assertNotIn('dot-bridge quick', result.stderr)
        self.assertEqual(config.read_text(), '{"userSettings":{"keep":true}}')

    def test_source_checkout_in_one_slot_can_install_the_other(self):
        for path in RUNTIME | {'install.py'}:
            dest = self.codex / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(install.ROOT / path, dest)
        skill = self.codex / 'SKILL.md'
        skill.rename(self.home / 'outside')
        skill.symlink_to(self.home / 'outside')
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_installer(self.codex / 'install.py')
        self.assertFalse(self.antigravity.exists())
        skill.unlink()
        (self.home / 'outside').rename(skill)
        self.run_installer(self.codex / 'install.py')
        self.assertFalse((self.codex / install.MANIFEST).exists())
        self.assert_runtime(self.antigravity)

    def previous_release(self, directory, paths):
        manifest = {}
        for path in paths:
            dest = directory / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b'previous release')
            manifest[path] = hashlib.sha256(dest.read_bytes()).hexdigest()
        (directory / install.MANIFEST).write_text(json.dumps(manifest))

    def test_ten_file_release_gains_references_without_overwriting_unknown_files(self):
        self.previous_release(self.codex, WITH_FIXED)
        self.assertEqual(install.status(self.home)['codex'], 'outdated')
        install.install(self.home, 'codex')
        self.assert_runtime(self.codex)
        self.previous_release(self.antigravity, WITH_FIXED)
        stray = self.antigravity / 'references/setup.md'
        stray.parent.mkdir()
        stray.write_text('my notes')
        self.assertEqual(install.status(self.home)['antigravity'], 'conflict')
        with self.assertRaises(SystemExit):
            install.install(self.home, 'antigravity')
        self.assertEqual(stray.read_text(), 'my notes')

    def test_previous_clients_upgrade_together_and_report_release_offline(self):
        for root in (self.codex, self.antigravity):
            self.previous_release(root, WITH_REFERENCES)
        self.assertEqual(install.status(self.home), dict.fromkeys(install.TARGETS, 'outdated'))
        install.install(self.home)
        for root in (self.codex, self.antigravity):
            self.assert_runtime(root)
            self.assertEqual((root / 'LICENSE').read_bytes(), (install.ROOT / 'LICENSE').read_bytes())
            result = subprocess.run([root / 'bin/dot-bridge', '--version'], cwd=self.home,
                                    env=dict(os.environ, HOME=str(self.home)), text=True,
                                    capture_output=True, check=True)
            self.assertEqual(result.stdout.strip(), f'dot-bridge {__version__}')
            self.assertEqual(result.stderr, '')

    def test_upgrade_preserves_untracked_license(self):
        self.previous_release(self.codex, WITH_REFERENCES)
        local = self.codex / 'LICENSE'
        local.write_text('personal')
        self.assert_conflict()
        self.assertEqual(local.read_text(), 'personal')

    def test_nine_file_release_adds_fixed_and_repairs_its_execute_bit(self):
        self.previous_release(self.codex, PREVIOUS)
        self.assertEqual(install.status(self.home)['codex'], 'outdated')
        install.install(self.home, 'codex')
        self.assert_runtime(self.codex)
        command = self.codex / 'bin/dot-fixed'
        command.chmod(0o644)
        self.assertEqual(install.status(self.home)['codex'], 'outdated')
        install.install(self.home, 'codex')
        self.assert_runtime(self.codex)
        command.write_text('edited')
        self.assert_conflict()
        self.assertEqual(command.read_text(), 'edited')

    def test_old_release_conflicting_fixed_file_or_symlink_blocks_both_upgrades(self):
        self.previous_release(self.codex, PREVIOUS)
        self.previous_release(self.antigravity, PREVIOUS)
        command = self.antigravity / 'bin/dot-fixed'
        target = self.home / 'outside'
        target.write_text('keep')
        for link in (None, target, self.home / 'missing'):
            with self.subTest(link=link):
                if link is None:
                    command.write_text('local')
                else:
                    command.symlink_to(link)
                self.assertEqual(install.status(self.home)['antigravity'], 'conflict')
                with self.assertRaises(SystemExit):
                    install.install(self.home)
                self.assertEqual((self.codex / 'SKILL.md').read_bytes(), b'previous release')
                self.assertFalse((self.codex / 'bin/dot-fixed').exists())
                if link is None:
                    self.assertEqual(command.read_text(), 'local')
                else:
                    self.assertEqual(command.readlink(), link)
                self.assertEqual(target.read_text(), 'keep')
                command.unlink()

    def test_updates_both_old_manifests_and_only_removes_tracked_files(self):
        self.previous_release(self.codex, FIRST)
        self.previous_release(self.antigravity, SECOND)
        extras = [self.codex / name for name in ('notes.txt', 'web/notes.txt', 'install.py')]
        for extra in extras:
            extra.write_text('personal')
        self.assertEqual(install.status(self.home), dict.fromkeys(install.TARGETS, 'outdated'))
        install.install(self.home)
        self.assertEqual(install.status(self.home), dict.fromkeys(install.TARGETS, 'installed'))
        self.assert_runtime(self.antigravity)
        self.assertFalse((self.antigravity / 'web').exists())
        for path in FIRST - RUNTIME:
            self.assertFalse((self.codex / path).exists())
        for extra in extras:
            self.assertEqual(extra.read_text(), 'personal')

    def test_locally_modified_legacy_files_block_both_updates(self):
        self.previous_release(self.codex, FIRST)
        self.previous_release(self.antigravity, SECOND)
        for name in SECOND - RUNTIME:
            path = self.antigravity / name
            path.write_text('edited')
            with self.assertRaises(SystemExit):
                install.install(self.home)
            self.assertEqual(path.read_text(), 'edited')
            self.assertEqual((self.codex / 'SKILL.md').read_bytes(), b'previous release')
            self.assertTrue((self.codex / 'web/index.html').exists())
            path.write_bytes(b'previous release')

    def test_partial_or_extended_manifest_cannot_authorize_deletion(self):
        for paths in (FIRST | {'install.py'}, SECOND | {'other.txt'}):
            self.previous_release(self.codex, paths)
            self.assert_conflict()
            self.assertTrue((self.codex / 'install.py').is_file())

    def test_edited_skill_is_preserved(self):
        install.install(self.home, 'codex')
        skill = self.codex / 'SKILL.md'
        skill.write_text('personal')
        self.assert_conflict()
        self.assertEqual(skill.read_text(), 'personal')

    def assert_conflict(self):
        self.assertEqual(install.status(self.home)['codex'], 'conflict')
        with self.assertRaises(SystemExit):
            install.install(self.home, 'codex')

    def test_symlinks_never_redirect_install(self):
        outside = self.home / 'other'
        outside.mkdir()
        for path in (self.home / '.agents', self.codex.parent, self.codex):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(outside)
            self.assert_conflict()
            path.unlink()
            self.assertEqual(list(outside.iterdir()), [])
        self.previous_release(self.codex, SECOND)
        for name in ('bin', 'SKILL.md', 'web', 'web/index.html', '.dot-bridge-files.json'):
            path = self.codex / name
            original = outside / path.name
            path.rename(original)
            path.symlink_to(original)
            self.assert_conflict()
            self.assertTrue(path.is_symlink())
            path.unlink()
            original.rename(path)

    def test_preflight_rejects_foreign_directory_before_either_write(self):
        self.antigravity.mkdir(parents=True)
        for value in (None, 'bad json', '[]', '{}', '{"../test":null}'):
            if value is not None:
                (self.antigravity / install.MANIFEST).write_text(value)
            with self.assertRaises(SystemExit):
                install.install(self.home)
            self.assertFalse(self.codex.exists())
        with self.assertRaises(SystemExit):
            install.install(self.home, '../invalid')
        self.assertEqual(install.install(self.home, 'codex'), [self.codex])
        (self.codex / 'SKILL.md').unlink()
        self.assert_conflict()


class LinkInstall(TestCase):
    """Run the documented commands as a new user with empty credentials and a fake gh."""

    def test_installed_clients_share_one_local_binding_and_reject_public_dispatch(self):
        with tempfile.TemporaryDirectory(prefix='new user ') as tmp:
            home = Path(tmp).resolve()
            tools = home / 'tools'
            tools.mkdir()
            gh = tools / 'gh'
            gh.write_text("""#!/bin/sh
case "$*" in
  "api --hostname github.com user --jq .login") echo demo ;;
  "api --hostname github.com --method GET repos/demo/public")
    echo '{"full_name":"demo/public","private":false,"visibility":"public"}' ;;
  *) touch "$HOME/unexpected-request"; exit 1 ;;
esac
""")
            gh.chmod(0o755)
            env = dict(HOME=str(home), DOT_BRIDGE_HOME=str(home/'state'),
                       PATH=os.pathsep.join([str(tools), str(Path(sys.executable).parent), '/usr/bin', '/bin']))

            def invoke(*args, stdin='', success=True):
                p = subprocess.run(args, env=env, cwd=home, text=True, input=stdin,
                                   timeout=15, capture_output=True)
                self.assertEqual(p.returncode == 0, success, p.stderr)
                return json.loads(p.stdout) if success else p.stderr

            setup = [sys.executable, '-IB', install.ROOT/'install.py', '--target', 'both', '--setup']
            results = invoke(*setup)
            self.assertEqual(results['login'], 'demo')
            self.assertEqual(results['setup']['dot_status'], 'missing')
            self.assertFalse((home/'state').exists())
            commands = [home/rel/'bin/dot-bridge' for rel in install.TARGETS.values()]
            link = 'https://chatgpt.com/dots/user~sample'
            self.assertTrue(invoke(commands[0], 'configure', stdin=link)['dot_configured'])
            previous = (home/'state/profile.json').read_bytes()
            self.assertTrue(invoke(*setup)['setup']['ready'])
            for cmd in commands:
                status = invoke(cmd, 'doctor')
                self.assertTrue(status['setup']['ready'])
                self.assertNotIn(link, json.dumps(status))
                self.assertIn('私有仓库', invoke(cmd, 'send', '--repo', 'demo/public',
                                             stdin='Example', success=False))
                self.assertEqual(invoke(cmd, 'list'), [])
            self.assertEqual((home/'state/profile.json').read_bytes(), previous)
            self.assertFalse((home/'unexpected-request').exists())
