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
FIXED = Path('bin/dot-fixed')
PREVIOUS = [
    Path('SKILL.md'), Path('agents/openai.yaml'), Path('bin/dot-bridge'),
    *(Path('dotbridge', name + '.py') for name in
      ('__init__', 'cli', 'common', 'repos', 'review', 'tasks')),
]
WITH_FIXED = PREVIOUS + [FIXED]
REFERENCES = [Path('references', name + '.md') for name in ('setup', 'recovery', 'projects', 'review')]
WITH_REFERENCES = WITH_FIXED + REFERENCES
FILES = WITH_REFERENCES + [Path('LICENSE')]
EXECUTABLES = {Path('bin/dot-bridge'), FIXED}
# Match each shipped manifest exactly, including the release before dot-fixed.
LEGACY = PREVIOUS + [Path('web/index.html'), Path('dotbridge/server.py')]
LEGACY_FULL = LEGACY + [Path('install.py'), Path('github-login.command'), Path('dotbridge/onboarding.py')]
KNOWN_MANIFESTS = [set(map(str, paths)) for paths in
                   (FILES, WITH_REFERENCES, WITH_FIXED, PREVIOUS, LEGACY, LEGACY_FULL)]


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
    # A file this release adds must not already exist: never overwrite unknown content.
    for new in FILES:
        if str(new) in saved:
            continue
        try:
            with _directory(home, relative / new.parent) as directory:
                os.stat(new.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        return 'conflict', {}
    current = saved == hashes
    for name in saved:
        path = Path(name)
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
    """Suggest only the dedicated executable. Host permissions are never written here."""
    command = installation / FIXED
    if (not command.is_absolute() or '..' in command.parts
            or not re.fullmatch(r'[\w./-]+', str(command))):
        return None
    return str(command)


def _replace(directory, name, body, mode, *, exclusive=False):
    tmp = '.dot-' + secrets.token_hex(12)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(body)
            os.fchmod(fd, mode)
        if exclusive:
            # A file appearing after preflight must never be overwritten.
            os.link(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.unlink(tmp, dir_fd=directory)
        else:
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
                    _replace(directory, file.name, body, 0o755 if file in EXECUTABLES else 0o644,
                             exclusive=file != MANIFEST and str(file) not in saved)
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f'无法安装 Skill，{exc}') from exc
    return [home / path for path in paths]


def setup_target(command, repo, ensure):
    """Bind once, keep existing identities, and never redirect a configured target on upgrade."""
    result = subprocess.run([command, 'doctor'], cwd=Path.home(), stdin=subprocess.DEVNULL,
                            capture_output=True, text=True)
    if result.returncode:
        raise SystemExit('安装已完成，环境检查失败，请运行 doctor。')
    info = json.loads(result.stdout)['setup']
    if info['github_error'] or info['dot_status'] not in ('missing', 'configured'):
        raise SystemExit(info['next_step'] or '请核对 GitHub 登录与现有 Dot 绑定。')
    if info['dot_status'] == 'missing':
        if sys.stdin.isatty():
            raise SystemExit('已安装，请从标准输入传入个人 Dot 链接完成首次绑定。')
        args = ['configure', '--ensure-repo'] if ensure else ['configure', '--repo', repo]
        return subprocess.run([command, *args], cwd=Path.home()).returncode
    if info['fixed_repo']:
        if repo is not None and info['fixed_repo'].casefold() != repo.casefold():
            raise SystemExit('已固定其他私库，保留原设置。明确切换时请单独使用 use-repo。')
        command = command.with_name(FIXED.name)
        args = []
    else:
        args = ['ensure-repo'] if ensure else ['use-repo', repo]
    return subprocess.run([command, *args], cwd=Path.home(), stdin=subprocess.DEVNULL).returncode


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='安装或更新 Dot Bridge Skill', allow_abbrev=False)
    parser.add_argument('--target', choices=[*TARGETS, 'both'], default='both')
    parser.add_argument('--setup', action='store_true', help='安装后用已安装的命令检查 GitHub 身份和 Dot 绑定，输出 JSON')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--repo', metavar='OWNER/NAME', help='安装后固定已有私库，首次从标准输入绑定 Dot')
    selection.add_argument('--ensure-repo', action='store_true', help='复用固定或专用私库，确认没有私库时才创建')
    args = parser.parse_args()
    if (args.repo is not None or args.ensure_repo) and not args.setup:
        parser.error('固定或自动创建私库须与 --setup 一起使用。')
    if os.name != 'posix' or sys.version_info < (3, 9):
        sys.exit('需要 macOS 或 Linux，以及 Python 3.9 或更高版本。')
    destinations = install(Path.home(), args.target)
    for destination in destinations:
        print(f'已安装 {destination}', file=sys.stderr)
    if args.setup:
        if args.target in ('both', 'antigravity'):
            prefix = quick_prefix(Path.home() / TARGETS['antigravity'])
            if prefix:
                print('反重力专用授权核验命令（未修改权限）', prefix, file=sys.stderr)
            else:
                print('安装路径需要转义，请保留逐次确认。', file=sys.stderr)
        # Both clients share one account and profile. Check it only once.
        if args.repo is not None or args.ensure_repo:
            sys.exit(setup_target(destinations[0] / 'bin/dot-bridge', args.repo, args.ensure_repo))
        result = subprocess.run([destinations[0] / 'bin/dot-bridge', 'doctor'],
                                cwd=Path.home(), stdin=subprocess.DEVNULL)
        sys.exit(result.returncode)
