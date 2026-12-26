"""Small subprocess boundary for Git and GitHub CLI. Never extract a token."""
from __future__ import annotations

import json
import os
import re
import subprocess
import unicodedata
from pathlib import Path


class BridgeError(RuntimeError):
    pass


def check_portable_paths(paths):
    """Reject names that would occupy the same file or directory on another client."""
    seen = {}
    for path in paths:
        while path:
            key = unicodedata.normalize('NFD', unicodedata.normalize('NFD', path).casefold())
            other = seen.get(key)
            if other is not None:
                if other != path:
                    raise BridgeError(f'路径冲突：{other!r} 与 {path!r} 仅大小写或 Unicode 写法不同。'
                                      '请先改名，确保文件和目录在不同电脑上也能区分。')
                break  # We already checked this path and its parents.
            seen[key] = path
            path = path.rpartition('/')[0]


_NETWORK = re.compile(r"(?i)could not resolve host|failed to connect|couldn't connect|connection timed out|"
                      r"operation timed out|proxy")
PROXY_HINT = ('（连接 GitHub 失败。Dot Bridge 不读取 ~/.gitconfig 里的代理设置；'
              '如果平时靠它联网，请改用 HTTPS_PROXY 环境变量。）')


def clean_error(value: str) -> str:
    value = re.sub(r'(?i)https?://[^\s/]+@', 'https://***@', value)
    value = re.sub(r'(?i)(?:gh[pousr]_|github_pat_)[\w-]+', '[redacted]', value)
    value = re.sub(r'\x1b\[[\d;]*[A-Za-z]', '', value)
    if 'HTTP 401' in value or 'gh auth login' in value:
        return '请在终端用 gh auth login --hostname github.com --web 登录，再重试。'
    return value.strip()[-900:]


def run(argv: list[str], cwd=None, *, input=None, env=None, timeout=120,
        check=True, strip=True) -> str:
    settings = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'GH_DEBUG'))}
    settings.update(GH_HOST='github.com', GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1',
                    GIT_TERMINAL_PROMPT='0', GIT_PAGER='cat', GH_PAGER='cat', NO_COLOR='1',
                    GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                    GIT_CONFIG_COUNT='3', GIT_CONFIG_KEY_0='core.hooksPath',
                    GIT_CONFIG_VALUE_0=os.devnull, GIT_CONFIG_KEY_1='credential.helper',
                    GIT_CONFIG_VALUE_1='!gh auth git-credential', GIT_CONFIG_KEY_2='core.fsmonitor',
                    GIT_CONFIG_VALUE_2='false')
    if env:
        settings.update(env)
    try:
        p = subprocess.run(argv, cwd=cwd, input=input, env=settings, timeout=timeout,
                           capture_output=True, text=True, encoding='utf-8', errors='replace')
    except FileNotFoundError as exc:
        raise BridgeError(f'找不到 {Path(argv[0]).name} 或工作目录。请检查安装与路径。') from exc
    except subprocess.TimeoutExpired as exc:
        raise BridgeError('操作超时。写入可能已经成功，请在 GitHub 核实后再试。') from exc
    if p.returncode and check:
        message = clean_error(p.stderr) or f'{Path(argv[0]).name} 失败，退出码 {p.returncode}。'
        if Path(argv[0]).name == 'git' and _NETWORK.search(p.stderr or ''):
            message += PROXY_HINT
        raise BridgeError(message)
    return p.stdout.strip() if strip else p.stdout


def gh(args: list[str], **kwargs) -> str:
    return run(['gh', *args], **kwargs)


def api(path: str, method='GET', data=None):
    if '://' in path or path.startswith(('-', '//')):
        raise BridgeError('GitHub API 路径无效。')
    args = ['api', '--hostname', 'github.com', '--method', method, path]
    opts = {}
    if data is not None:
        args.extend(['--input', '-'])
        opts['input'] = json.dumps(data, ensure_ascii=False)
    out = gh(args, **opts)
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError as exc:
        raise BridgeError('GitHub 未返回预期的 JSON，请检查网络。') from exc


def validate_repo(repo: str) -> str:
    if not isinstance(repo, str) or not re.fullmatch(
            r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[.A-Za-z0-9_-]{1,100}', repo):
        raise BridgeError('请填写 GitHub 仓库名，格式为 OWNER/NAME。')
    if repo.split('/')[1] in ('.', '..') or repo.lower().endswith('.git'):
        raise BridgeError('仓库名无效，请移除 .git 后缀。')
    return repo


def private_repo(repo: str) -> dict:
    item = api(f'repos/{validate_repo(repo)}')
    if (not isinstance(item, dict) or item.get('private') is not True or
            item.get('visibility', 'private') != 'private' or
            item.get('full_name', '').lower() != repo.lower()):
        raise BridgeError('只允许指定的 GitHub 私有仓库。请检查可见性、权限和仓库名称。')
    return item
