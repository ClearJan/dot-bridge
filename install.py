"""Install self-contained skill copies, leaving unrelated skills untouched."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
TARGETS = {
    'codex': Path('.agents/skills/dot'),
    'antigravity': Path('.gemini/config/skills/dot'),
}
MANIFEST = Path('.dot-bridge-files.json')
FILES = [
    Path('SKILL.md'), Path('agents/openai.yaml'), Path('bin/dot-bridge'),
    *(Path('dotbridge', name + '.py') for name in
      ('__init__', 'cli', 'common', 'repos', 'review', 'tasks')),
]
EXECUTABLES = {Path('bin/dot-bridge')}
# Only the two previously shipped file sets may authorize removal during upgrades.
LEGACY = FILES + [Path('web/index.html'), Path('dotbridge/server.py')]
LEGACY_FULL = LEGACY + [Path('install.py'), Path('github-login.command'), Path('dotbridge/onboarding.py')]
KNOWN_MANIFESTS = [set(map(str, paths)) for paths in (FILES, LEGACY, LEGACY_FULL)]


@contextmanager
def _directory(root, relative, create=False):
    """Open one component at a time so writes cannot follow a redirected parent."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in relative.parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _payload():
    data = {}
    for path in FILES:
        with _directory(ROOT, path.parent) as directory:
            data[path], _ = _read(directory, path.name)
    hashes = {str(path): hashlib.sha256(body).hexdigest() for path, body in data.items()}
    data[MANIFEST] = (json.dumps(hashes, indent=2) + '\n').encode()
    return data, hashes


def _read(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, 'rb') as stream:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError(f'文件类型异常 {name}')
        return stream.read(), mode


def _verify(directory, path, saved):
    body, mode = _read(directory, path.name)
    if hashlib.sha256(body).hexdigest() != saved[str(path)]:
        raise ValueError(f'存在本地修改 {path}')
    return mode


def _inspect(home, relative, hashes):
    try:
        with _directory(home, relative) as directory:
            # A checkout in one skill slot can install the other host in place.
            if os.path.samestat(os.fstat(directory), ROOT.stat()):
                return 'installed', {}
            try:
                manifest, _ = _read(directory, MANIFEST.name)
            except FileNotFoundError:
                return 'conflict', {}
    except FileNotFoundError:
        return 'missing', {}
    saved = json.loads(manifest)
    if not isinstance(saved, dict) or saved.keys() not in KNOWN_MANIFESTS:
        return 'conflict', {}
    current = saved == hashes
    for path in LEGACY_FULL:
        if str(path) not in saved:
            continue
        with _directory(home, relative / path.parent) as directory:
            mode = _verify(directory, path, saved)
        if path in EXECUTABLES and not mode & stat.S_IXUSR:
            current = False
    return ('installed' if current else 'outdated'), saved


def _state(home, relative, hashes):
    try:
        return _inspect(home, relative, hashes)
    except (OSError, ValueError, RecursionError):
        return 'conflict', {}


def status(home):
    try:
        _, hashes = _payload()
    except (OSError, ValueError, RuntimeError):
        return {name: 'conflict' for name in TARGETS}
    return {name: _state(Path(home), path, hashes)[0] for name, path in TARGETS.items()}


def quick_prefix(installation):
    """Suggest a literal UI prefix only. Host permissions are never written here."""
    command = installation / 'bin/dot-bridge'
    if (not command.is_absolute() or '..' in command.parts
            or not re.fullmatch(r'[\w./-]+', str(command))):
        return None
    return f'{command} quick'


def _replace(directory, name, body, mode):
    tmp = '.dot-' + secrets.token_hex(12)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(body)
            os.fchmod(fd, mode)
        os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
    except OSError:
        os.unlink(tmp, dir_fd=directory)
        raise


def _remove_legacy(home, relative, saved):
    for path in LEGACY_FULL:
        if path in FILES or str(path) not in saved:
            continue
        with _directory(home, relative / path.parent) as directory:
            _verify(directory, path, saved)
            os.unlink(path.name, dir_fd=directory)
    if 'web/index.html' in saved:
        with _directory(home, relative) as directory:
            try:
                os.rmdir('web', dir_fd=directory)
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise


def install(home, target='both'):
    if target not in (*TARGETS, 'both'):
        raise SystemExit('请选择 codex、antigravity 或 both。')
    home = Path(home)
    paths = list(TARGETS.values()) if target == 'both' else [TARGETS[target]]
    try:
        data, hashes = _payload()
        states = {path: _state(home, path, hashes) for path in paths}
        for path, (state, _) in states.items():
            if state == 'conflict':
                raise SystemExit(f'目录冲突、软链接或本地修改，请先核对 {home / path}')
        if not home.exists():
            home.mkdir(mode=0o700, parents=True)
        for path, (state, saved) in states.items():
            if state == 'installed':
                continue
            for file, body in data.items():  # Commit the manifest last.
                if file == MANIFEST:
                    _remove_legacy(home, path, saved)
                with _directory(home, path / file.parent, create=True) as directory:
                    if str(file) in saved:
                        _verify(directory, file, saved)
                    _replace(directory, file.name, body, 0o755 if file in EXECUTABLES else 0o644)
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f'无法安装 Skill，{exc}') from exc
    return [home / path for path in paths]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='安装或更新 Dot Bridge Skill')
    parser.add_argument('--target', choices=[*TARGETS, 'both'], default='both')
    parser.add_argument('--setup', action='store_true', help='安装后用已安装的命令检查 GitHub 身份和 Dot 绑定，输出 JSON')
    args = parser.parse_args()
    if os.name != 'posix' or sys.version_info < (3, 9):
        sys.exit('需要 macOS 或 Linux，以及 Python 3.9 或更高版本。')
    destinations = install(Path.home(), args.target)
    for destination in destinations:
        print(f'已安装 {destination}', file=sys.stderr)
    if args.setup:
        if args.target in ('both', 'antigravity'):
            prefix = quick_prefix(Path.home() / TARGETS['antigravity'])
            if prefix:
                print('反重力可选终端命令前缀（仅供本人确认，未修改权限）', prefix, file=sys.stderr)
            else:
                print('安装路径需要转义，请保留逐次确认。', file=sys.stderr)
        # Both clients share one account and profile. Check it only once.
        result = subprocess.run([destinations[0] / 'bin/dot-bridge', 'doctor'],
                                cwd=Path.home(), stdin=subprocess.DEVNULL)
        sys.exit(result.returncode)
