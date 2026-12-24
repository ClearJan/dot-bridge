"""Run the documented commands as a new user with empty credentials and a fake gh."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

import install


class LinkInstall(unittest.TestCase):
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
