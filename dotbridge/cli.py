"""Command line tools for the Dot chat skill."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import __version__, repos, review, tasks
from .common import BridgeError

INSTALL_ROOT = Path(__file__).resolve().parents[1]
INSTALLS = {'codex': Path('.agents/skills/dot'), 'antigravity': Path('.gemini/config/skills/dot')}
MANIFEST = '.dot-bridge-files.json'


def install_check():
    """Compare this copy's manifest with the other client's copy. Read-only."""
    home = Path.home()
    me = next((name for name, rel in INSTALLS.items() if (home / rel).resolve() == INSTALL_ROOT), None)
    if me is None or not (INSTALL_ROOT / MANIFEST).is_file():
        return dict(client=me or 'source', peer=None, peer_status='not_applicable')
    peer = next(name for name in INSTALLS if name != me)
    try:
        mine = json.loads((INSTALL_ROOT / MANIFEST).read_text())
        other = json.loads((home / INSTALLS[peer] / MANIFEST).read_text())
    except FileNotFoundError:
        return dict(client=me, peer=peer, peer_status='missing')
    except (OSError, ValueError):
        return dict(client=me, peer=peer, peer_status='unknown')
    return dict(client=me, peer=peer, peer_status='same' if mine == other else 'mismatch')


def proxy_check():
    """Git here ignores ~/.gitconfig. Warn when a proxy lives only there. Read-only."""
    if any(os.environ.get(k) for k in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')):
        return ''
    git = git_path()
    if not git:
        return ''
    try:
        value = subprocess.run([git, 'config', '--global', '--get-urlmatch', 'http.proxy',
                                'https://github.com'], capture_output=True, text=True, timeout=5,
                               stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''
    if not value:
        return ''
    return ('~/.gitconfig 里设置了 Git 代理，但 Dot Bridge 为安全不读取全局 Git 配置。'
            '如果同步或取回代码时连不上 GitHub，请在终端设置 HTTPS_PROXY 环境变量。')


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
    installs = install_check()
    hints = [h for h in (proxy_check(),) if h]
    if installs['peer_status'] == 'mismatch':
        hints.append(f"{installs['peer']} 的 Dot 技能版本与当前不同，请在源码目录运行 python3 install.py --target both 统一版本。")
    setup = dict(git=bool(git), gh=bool(gh), github_error=error, dot_configured=bound,
                 dot_status=status, fixed_repo=target, ready=bound, next_step=error or next_step,
                 install=installs, hints=hints)
    return dict(version=__version__, login=login, repo=repo, git=git, gh=gh, python=sys.version.split()[0],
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
    if cmd == 'reconcile':
        return tasks.reconcile(args.id, clear_absent=args.clear_absent)
    if cmd == 'projects':
        return tasks.projects()
    if cmd in ('dispatch', 'send'):
        repo = args.repo
        if not repo and args.new:
            raise BridgeError('请用 --repo 指定目标私库。')
        if args.folder and not args.digest:
            raise BridgeError('上传前请执行 preview，核对清单并传入 --digest。')
        prompt = args.prompt if args.prompt is not None else sys.stdin.read()
        return tasks.send(repo=repo, direct=cmd == 'dispatch', create=args.new, folder=args.folder,
                          include_changes=bool(args.folder), digest=args.digest, title=args.title,
                          prompt=prompt, request_id=args.request_id, project=args.project,
                          overwrite_remote=args.overwrite_remote, conflict_token=args.conflict_token,
                          allow_foreign_origin=args.allow_foreign_origin,
                          fresh=getattr(args, 'fresh', False))
    if cmd == 'list':
        refreshed = tasks.refresh_all() if args.refresh else None
        rows = [{k: t.get(k) for k in ('id', 'repo', 'project', 'issue', 'title', 'state', 'created_at',
                                       'checked_at', 'verified', 'blocked_by', 'issue_url', 'pr_url')}
                for t in tasks.history()]
        if refreshed is None:
            return rows
        return dict(refreshed=refreshed, note='只刷新了进度；基准和差异请用 status 任务ID 核对。', tasks=rows)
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
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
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
        send = sub.add_parser(cmd, help=help_text, allow_abbrev=False)
        send.add_argument('--repo', required=cmd == 'send', help='OWNER/NAME')
        send.add_argument('--new', action='store_true', help='新建当前账号下的私库')
        send.add_argument('--folder')
        send.add_argument('--digest')
        send.add_argument('--title', default='')
        send.add_argument('--prompt')
        send.add_argument('--request-id')
        send.add_argument('--project', metavar='NAME', help='使用固定私库里的 projects/NAME 分支')
        send.add_argument('--overwrite-remote', action='store_true',
                          help='本人核对同步清单后，与 --conflict-token 一起使用')
        send.add_argument('--conflict-token', metavar='HASH',
                          help='本次冲突提示中的确认值，目标提交或本机预览变化后失效')
        send.add_argument('--allow-foreign-origin', action='store_true',
                          help='允许同步 origin 不属于本人的文件夹')
        if cmd == 'dispatch':
            send.add_argument('--fresh', action='store_true', help='明确另开一单，即使同样的任务仍在进行')
    lister = sub.add_parser('list', help='当前账号的本机任务记录')
    lister.add_argument('--refresh', action='store_true', help='每批最多 25 张工单，刷新未结束任务的进度')
    sub.add_parser('projects', help='列出本机记录的项目与对应分支')
    recon = sub.add_parser('reconcile', help='核对写入结果不明的工单，不会建单')
    recon.add_argument('id')
    recon.add_argument('--clear-absent', action='store_true',
                       help='确认 GitHub 上没有该单后清除标记（需等待 10 分钟）')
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
