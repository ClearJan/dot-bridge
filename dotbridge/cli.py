"""Command line tools for the Dot chat skill."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys

from . import repos, review, tasks
from .common import BridgeError


def git_path():
    path = shutil.which('git')
    if sys.platform == 'darwin' and path == '/usr/bin/git':
        # Avoid launching the macOS developer tools installation prompt.
        if not (Path('/Library/Developer/CommandLineTools/usr/bin/git').is_file()
                or Path('/Applications/Xcode.app/Contents/Developer/usr/bin/git').is_file()):
            return None
    return path


def doctor():
    """One bounded identity check. Never create a profile or print private URLs."""
    git, gh = git_path(), shutil.which('gh')
    login = repo = target = error = next_step = ''
    status = 'unverified'
    if git:
        try:
            repo = tasks.local_repo(str(Path.cwd()))
        except (BridgeError, OSError):
            pass  # A local origin is optional for remote-only dispatch.
    if not gh:
        error = '请从 https://cli.github.com/ 安装 GitHub CLI，确保 gh 在 PATH 中，再运行 doctor。'
    else:
        try:
            login = tasks.account()
            cfg = tasks.read_profile(login)
            if cfg is not None:
                target = cfg.get('repo', '')
            if cfg is None or cfg.get('dot_url') == tasks.DOT:
                status = 'missing'
                next_step = tasks.BIND_HINT
            elif tasks.is_bound(cfg.get('dot_url')):
                status = 'configured'
            else:
                status = 'invalid'
                next_step = '已保存的 Dot 地址无效。请与本人核对原对话后再运行 configure 更新绑定。'
        except BridgeError as exc:
            error = str(exc)
        except OSError:
            error = '无法读取本机配置，请检查 DOT_BRIDGE_HOME 的访问权限后重试。'
    bound = status == 'configured'
    setup = dict(git=bool(git), gh=bool(gh), github_error=error, dot_configured=bound,
                 dot_status=status, fixed_repo=target, ready=bound, next_step=error or next_step)
    return dict(login=login, repo=repo, git=git, gh=gh, python=sys.version.split()[0],
                dot_configured=bound, setup=setup)


def execute(args):
    cmd = args.command
    if cmd == 'doctor':
        return doctor()
    if cmd in ('configure', 'use-repo', 'ensure-repo'):
        url = getattr(args, 'dot_url', None)
        ensure = cmd == 'ensure-repo' or getattr(args, 'ensure_repo', False)
        if ensure and url is not None:
            raise BridgeError('使用 --ensure-repo 时请从标准输入提供 Dot 地址。')
        if cmd == 'configure' and url is None:
            url = sys.stdin.read(4098).removesuffix('\n').removesuffix('\r')
        cfg = tasks.configure(url, repo=getattr(args, 'repo', None), ensure_repo=ensure)
        result = {'login': cfg['login'], 'dot_configured': True}
        if cfg.get('repo'):
            result['repo'] = cfg['repo']
        return result
    if cmd == 'destination':
        return tasks.profile()['dot_url']
    if cmd == 'repos':
        return repos.list_repos()
    if cmd == 'preview':
        return repos.preview(args.folder)
    if cmd == 'quick':
        if args.prompt is None:
            if args.repo != 'default':
                raise BridgeError('请提供任务正文。只有 quick default 可以省略正文做只读检查。')
            cfg = tasks.profile()
            if not cfg.get('repo'):
                raise BridgeError('尚未固定私库，请先用 use-repo OWNER/NAME 设置。')
            repo = tasks.check_target(cfg['repo'], cfg['login'])
            return dict(action='ready', repo=repo, login=cfg['login'], dot_configured=True)
        return tasks.send(repo=args.repo, prompt=args.prompt, direct=True, owner_only=True)
    if cmd == 'resume':
        return tasks.resume(args.id)
    if cmd in ('dispatch', 'send'):
        repo = args.repo
        if not repo and args.new:
            raise BridgeError('请用 --repo 指定目标私库。')
        if args.folder and not args.digest:
            raise BridgeError('上传前请执行 preview，核对清单并传入 --digest。')
        prompt = args.prompt if args.prompt is not None else sys.stdin.read()
        return tasks.send(repo=repo, direct=cmd == 'dispatch', create=args.new, folder=args.folder,
                          include_changes=bool(args.folder), digest=args.digest, title=args.title,
                          prompt=prompt, request_id=args.request_id)
    if cmd == 'list':
        return [{k: t.get(k) for k in ('id', 'repo', 'issue', 'title', 'state', 'created_at', 'issue_url', 'pr_url')}
                for t in tasks.history()]
    if cmd == 'status':
        return tasks.refresh(args.id)
    if cmd == 'diff':
        return review.diff(tasks.get_task(args.id))
    if cmd == 'checkout':
        return tasks.checkout(args.id, args.dest)
    if cmd == 'handoff':
        return tasks.get_task(args.id)['handoff']
    raise BridgeError('请选择一个子命令。')


def parser():
    p = argparse.ArgumentParser(prog='dot-bridge', description='Dot 聊天技能 · GitHub 私库派单与取回')
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor', help='只读检查工具、GitHub 身份与本机绑定')
    setup = sub.add_parser('configure', help='绑定本人 Dot 对话，未传 --dot-url 时读取标准输入',
                           allow_abbrev=False)
    setup.add_argument('--dot-url', metavar='URL')
    target = setup.add_mutually_exclusive_group()
    target.add_argument('--repo', help='绑定时同时固定一个已有私库')
    ensure_help = f'复用固定私库或本人 {tasks.DEFAULT_REPO}，仅在本人没有私库时创建该专用私库'
    target.add_argument('--ensure-repo', action='store_true', help=ensure_help + '，Dot 地址从标准输入读取')
    sub.add_parser('ensure-repo', help='已绑定 Dot 时，' + ensure_help)
    single = sub.add_parser('use-repo', help='固定或切换唯一派单私库，不建库也不发单')
    single.add_argument('repo', metavar='OWNER/NAME')
    sub.add_parser('destination', help='验证 GitHub 身份后读取已绑定的 Dot 对话地址')
    sub.add_parser('repos', help='列出可写私库')
    prev = sub.add_parser('preview', help='预览项目文件，不上传')
    prev.add_argument('folder')
    quick = sub.add_parser('quick', help='仅向本人已有私库派单，单独运行 quick default 只读核验固定私库',
                           allow_abbrev=False)
    quick.add_argument('repo', metavar='OWNER/NAME|default')
    quick.add_argument('prompt', metavar='TASK', nargs='?')
    for cmd, help_text in [('dispatch', '一次建单并返回浏览器通知参数，重复请求仅返回原单'),
                           ('send', '仅建单，不返回 Dot 地址')]:
        send = sub.add_parser(cmd, help=help_text)
        send.add_argument('--repo', required=cmd == 'send', help='OWNER/NAME')
        send.add_argument('--new', action='store_true', help='新建当前账号下的私库')
        send.add_argument('--folder')
        send.add_argument('--digest')
        send.add_argument('--title', default='')
        send.add_argument('--prompt')
        send.add_argument('--request-id')
    sub.add_parser('list', help='当前账号的本机任务记录')
    for cmd in ['resume', 'status', 'diff', 'handoff', 'checkout']:
        s = sub.add_parser(cmd)
        s.add_argument('id')
        if cmd == 'checkout':
            s.add_argument('--dest')
    return p


def main():
    try:
        value = execute(parser().parse_args())
        print(value if isinstance(value, str) else json.dumps(value, indent=2, ensure_ascii=False))
        return 0
    except (BridgeError, ValueError, OSError) as e:
        print(f'Dot Bridge · {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
