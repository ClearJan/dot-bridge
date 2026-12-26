"""GitHub private bases and filtered, history-free local snapshot imports."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
from tempfile import TemporaryDirectory
import time
from urllib.parse import quote

from .common import BridgeError, api, check_portable_paths, private_repo, run, validate_repo


_CACHE = (".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
          ".mypy_cache", ".tox", ".gradle", ".next", ".cache", ".DS_Store", ".idea")
_NO_IMPORT = {".git", ".gnupg", ".aws", ".ssh", ".docker", ".kube", ".azure", ".terraform"}
_PRIVATE = re.compile(
    r"(^|/)(?:\.env(?:$|\.)|\.envrc$|\.npmrc$|\.netrc$|\.pypirc$|\.git-credentials$|"
    r"\.config/|\.github/(?:actions|workflows)/|id_(?:rsa|dsa|ecdsa|ed25519)(?:\.|$)|"
    r"(?:credentials?|secrets?|private[-_]?key|service[-_]?account|client[-_]?secret)"
    r"(?:$|[-_./])|(?:auth|token|cookies)(?:$|\.(?:json|ya?ml|txt|toml|ini)$)|"
    r"[^/]*(?:firebase-adminsdk|credentials|service[-_]?account|client[-_]?secret)[^/]*\.json$|"
    r"[^/]*\.(?:key|pem|p12|pfx|jks|keystore|kdbx|tfstate|mobileprovision|sqlite3?|db|"
    r"bundle|zip|gz|tgz|tar|7z|rar|log)$)", re.I,
)
_TOKEN = re.compile(
    rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|"
    rb"(?:gh[pousr]_|github_pat_|sk-(?:proj-|ant-)?|xox[baprs]-)[A-Za-z0-9_-]{16,}|"
    rb"(?i:authorization\s*:\s*(?:basic|bearer)\s+[\w./+=-]{12,})|"
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35}|"
    rb"(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^/\s:@]+:[^/\s@]+@|"
    rb"""(?im:(?:^|[{,])[ \t]*(?:export[ \t]+)?["']?[\w.-]*"""
    rb"""(?:password|passwd|token|api[_-]?key|secret|access_key_id)["']?[ \t]*[:=][ \t]*"""
    rb"""(?:["'][^"'\r\n$<]{6,}["']|[A-Za-z0-9._=/-]{6,}[ \t]*(?:$|[,}#])))"""
)
_MAX_FILE = 100 * 1024 * 1024
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
_GITHUB_ORIGIN = re.compile(
    r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+)/[\w.-]+?(?:\.git)?/?", re.I)


def list_repos() -> list[dict]:
    """Return writable private personal, collaborator and organization repos."""
    result = {}
    page = 1
    while True:
        rows = api("user/repos?visibility=private&affiliation=owner,collaborator,"
                   f"organization_member&sort=updated&per_page=100&page={page}")
        for item in rows:
            if (item.get("private") is True and item.get("visibility", "private") == "private"
                    and (item.get("permissions") or {}).get("push")
                    and not item.get("archived") and not item.get("disabled")):
                repo = validate_repo(item["full_name"])
                result[repo] = {"repo": repo, "description": item.get("description") or "",
                                "updated": item.get("updated_at") or ""}
        if len(rows) < 100:
            return list(result.values())
        page += 1


def _folder(folder: str) -> Path:
    if not folder or not folder.strip():
        raise BridgeError("请指定项目文件夹。")
    root = Path(folder).expanduser().resolve()
    if (not root.is_dir() or root == root.parent or root == Path.home().resolve()
            or any(part.lower() in _NO_IMPORT for part in root.parts)):
        raise BridgeError("请选择具体的项目文件夹，不能选择根目录或整个用户目录。")
    return root


def _git(cwd: Path, *args: str, **kwargs) -> str:
    return run(["git", *args], cwd=cwd, env={"GIT_ALLOW_PROTOCOL": "https"}, **kwargs)


def _same_origin(root: Path, repo: str) -> None:
    if not (root / ".git").exists():
        raise BridgeError("同步已有仓库时，请选择该仓库的本地 Git 根目录，或改为新建私库。")
    origin = _git(root, "config", "--local", "--no-includes", "--get-all",
                  "remote.origin.url", check=False)
    if not re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                        + re.escape(repo) + r"(?:\.git)?/?", origin, re.I):
        raise BridgeError("本地 origin 和所选 GitHub 私库不一致，已停止。请核对项目或新建私库。")


def _scan(root: Path, staging: Path, *, copy: bool) -> dict:
    # Use Git's nested .gitignore rules, including for a non-repository.
    options = ["ls-files", "-z", "--others", "--exclude-standard", "--deduplicate",
               *("--exclude=" + name for name in _CACHE)]
    if (root / ".git").exists():
        paths = _git(root, *options, "--cached", strip=False)
    else:
        paths = _git(root, "--git-dir=" + str(staging / ".git"),
                     "--work-tree=" + str(root), *options, strip=False)
    files, skipped = [], []
    digest = hashlib.sha256()
    total = 0
    candidates = []
    for name in sorted(set(paths.split("\0")) - {""}):
        if (name.endswith("/") or name.startswith("/") or ".." in Path(name).parts
                or any(ord(c) < 32 or c == "\\" for c in name)
                or any(part in _CACHE or part.lower() in _NO_IMPORT for part in Path(name).parts)
                or _PRIVATE.search(name)):
            skipped.append(name)
            continue
        candidates.append(name)
    check_portable_paths(candidates)
    for name in candidates:
        src = root / name
        if not src.is_file() or src.is_symlink() or src.resolve() != src:
            skipped.append(name)
            continue
        meta = src.stat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_size >= _MAX_FILE:
            skipped.append(name)
            continue
        with os.fdopen(os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fp:
            data = fp.read(_MAX_FILE)
        if len(data) >= _MAX_FILE or _TOKEN.search(data):
            skipped.append(name)
            continue
        executable = bool(meta.st_mode & stat.S_IXUSR)
        # Unambiguous path, mode and content framing binds the preview to
        # these exact bytes. The copy below never reopens a previewed source.
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(b"x" if executable else b"-")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
        if copy:
            dest = staging / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as out:
                out.write(data)
            if executable:
                dest.chmod(0o700)
        files.append(name)
        total += len(data)
    return {"files": files, "count": len(files), "bytes": total, "skipped": skipped,
            "digest": digest.hexdigest()}


def preview(folder: str) -> dict:
    root = _folder(folder)
    with TemporaryDirectory(prefix="dot-preview-") as tmp:
        staging = Path(tmp)
        _git(staging, "init", "--quiet", "--template=")
        return _scan(root, staging, copy=False)


def _head(repo: str, branch: str, *, fresh: bool = False) -> str:
    # A just-created ref can take a moment to appear in GitHub's REST API.
    # Retry only reads. Never repeat a POST or push on an ambiguous failure.
    for wait in ((0, 1, 2) if fresh else (0,)):
        if wait:
            time.sleep(wait)
        try:
            ref = api(f"repos/{repo}/git/ref/heads/{quote(branch, safe='/')}")
            break
        except BridgeError as exc:
            if not fresh or not any(code in str(exc) for code in ("HTTP 404", "HTTP 409")):
                raise BridgeError(f"无法读取 {repo} 的 {branch}，请确认分支已经初始化并可访问。") from exc
    else:
        raise BridgeError(f"暂时无法验证 {repo} 的 {branch}。请核对 GitHub 上已创建的内容。")
    sha = ref.get("object", {}).get("sha") or ""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise BridgeError("GitHub 未返回可验证的起始提交。")
    return sha


def _publish(staging: Path, repo: str, branch: str, new: bool, *, checkpoint=None) -> tuple[str, str]:
    """Overlay source files on a fetched base. A missing file never means delete."""
    url = f"https://github.com/{repo}.git"

    def git(*args, **kwargs):
        return _git(staging, *args, **kwargs)

    parent = []
    base = branch
    if not new:
        git("fetch", "--no-tags", "--depth=1", url, f"refs/heads/{branch}", timeout=300)
        parent = ["-p", git("rev-parse", "--verify", "FETCH_HEAD^{commit}")]
        base = "dot/input-" + secrets.token_hex(8)

    # Index only copied files, then overlay them on the original remote tree.
    git("add", "--force", "--all", "--", ".")
    additions = _entries(git("ls-files", "-sz", strip=False), tree=False)
    tip = parent[1] if parent else None
    tree = _write_overlay(git, tip, _read_tree(git, tip) if tip else {}, additions)
    if parent and tree == git("rev-parse", parent[1] + "^{tree}"):
        return branch, parent[1]
    sha = git("-c", "user.name=Dot Bridge", "-c", "user.email=dot-bridge@example.invalid",
              "commit-tree", tree, *parent, "-m", "Import Dot Bridge snapshot")
    # A large import can outlive the initial visibility check.
    info = private_repo(repo)
    if checkpoint:
        checkpoint(info, base, sha)
    git("-c", "http.followRedirects=false", "push", "--no-follow-tags",
        url, f"{sha}:refs/heads/{base}", timeout=300)
    if _head(repo, base, fresh=True) != sha:
        raise BridgeError(f"远端分支 {base} 与快照不一致，任务未派发。")
    return base, sha


def project_branch(slug: str) -> str:
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise BridgeError("项目名只能使用小写字母、数字和连字符，最长 39 个字符。")
    return "projects/" + slug


def _foreign_origin(root: Path, login: str) -> bool:
    """True when the folder's origin is not a GitHub repository owned by this login.

    Git discovers an enclosing repository, so a subfolder of an organisation's
    checkout is detected too.
    """
    origins = _git(root, "config", "--no-includes", "--get-all",
                   "remote.origin.url", check=False).splitlines()
    for origin in filter(None, (o.strip() for o in origins)):
        match = _GITHUB_ORIGIN.fullmatch(origin)
        if not match or match.group(1).casefold() != login.casefold():
            return True
    return False


def _entries(text: str, *, tree: bool) -> dict:
    """Retain every entry, including directories, symlinks and submodules."""
    found = {}
    for line in text.split("\0"):
        if not line:
            continue
        meta, path = line.split("\t", 1)
        parts = meta.split()
        mode, sha = parts[0], parts[2 if tree else 1]
        if path in found or "\ufffd" in path or "\n" in path:
            raise BridgeError("Git 文件路径无法无损核对，已停止同步。")
        if not tree and mode not in ("100644", "100755"):
            raise BridgeError("快照中有非普通文件，已停止同步。")
        # A directory's ID changes when we edit a child. Verify the children
        # individually and keep its path so even empty directories are guarded.
        found[path] = mode if mode == "040000" else f"{mode} {sha}"
    return found


def _read_tree(git, revision: str) -> dict:
    return _entries(git("ls-tree", "-rtz", revision, strip=False), tree=True)


def _write_overlay(git, tip: str | None, remote: dict, additions: dict) -> str:
    """Build and independently verify the exact tree before any network write."""
    expected = remote.copy()
    rows = []
    for path, entry in additions.items():
        if path in remote and not remote[path].startswith(("100644 ", "100755 ")):
            raise BridgeError(f"路径冲突：{path!r} 会替换远端目录、符号链接或子模块。请先改名。")
        parent = path.rpartition("/")[0]
        while parent:
            if expected.setdefault(parent, "040000") != "040000":
                raise BridgeError(f"路径冲突：{path!r} 需要用目录替换远端的 {parent!r}。请先改名。")
            parent = parent.rpartition("/")[0]
        expected[path] = entry
        rows.append(f"{entry} 0\t{path}")
    check_portable_paths(expected)
    if tip:
        git("read-tree", tip)
        if rows:
            git("update-index", "-z", "--index-info", input="\0".join(rows) + "\0")
    tree = git("write-tree")
    if _read_tree(git, tree) != expected:
        raise BridgeError("生成的文件树与预期不符，存在意外删除或覆盖的风险，尚未上传。")
    return tree


def merge_overlay(local: dict, base: dict, remote: dict) -> tuple[list, list]:
    """Three-way per-file decision. `base` is the local manifest at the previous sync.

    A file the user did not touch since the last sync keeps the remote version, so a
    merged Dot PR is never reverted. A file only the user changed is uploaded. A file
    both sides changed differently is a conflict. Nothing is ever deleted.
    """
    take, conflicts = [], []
    for path, value in sorted(local.items()):
        before, now = base.get(path), remote.get(path)
        if value == before or value == now:
            continue
        if now == before:
            take.append(path)
        else:
            conflicts.append(path)
    return take, conflicts


def _confirm_overlay(repo, branch, tip, digest, take, conflicts, adopt, overwrite_remote, conflict_token):
    """Each approval is specific to one inspected remote commit and local plan."""
    if not conflicts and not adopt:
        if overwrite_remote or conflict_token is not None:
            raise BridgeError("当前无需覆盖确认。请去掉覆盖参数，重新核对项目和预览。")
        return
    plan = ["project-sync-v1", repo.casefold(), branch, tip, digest, take, conflicts, adopt]
    token = hashlib.sha256(json.dumps(plan).encode()).hexdigest()
    if overwrite_remote and conflict_token == token:
        return
    if overwrite_remote or conflict_token is not None:
        raise BridgeError("覆盖确认缺失或已失效。请去掉覆盖参数，重新核对本机预览与远端冲突。尚未上传。")
    reason = ""
    if adopt:
        reason = ("远端已有同名项目，本机没有同步记录。若是另一个项目，请换项目名。"
                  "确认属于同一项目才可接入。")
    if take:
        reason += f"将同步以下无冲突路径 {json.dumps(take, ensure_ascii=False)}。"
    if conflicts:
        reason += f"将覆盖以下冲突路径 {json.dumps(conflicts, ensure_ascii=False)}。"
    raise BridgeError(f"目标 {repo} 的 {branch} 分支，提交 {tip}。{reason}尚未上传。"
                      "可先在本机合并并重新预览。仅在本人确认当前清单后才加 "
                      f"--overwrite-remote --conflict-token {token}")


def _project_default(repo: str, branch: str) -> str:
    info = private_repo(repo)
    if info.get("archived") or info.get("disabled") or not (info.get("permissions") or {}).get("push"):
        raise BridgeError("请选择有写权限且未归档的私有仓库。")
    default = info.get("default_branch") or "main"
    if branch == default:
        raise BridgeError("项目分支与仓库默认分支相同，请换一个项目名。")
    return default


def prepare_project(repo: str, slug: str, *, login: str, folder: str | None = None,
                    expected_digest: str | None = None, base_files: dict | None = None,
                    overwrite_remote: bool = False, allow_foreign_origin: bool = False,
                    conflict_token: str | None = None, last_sync: str | None = None) -> dict:
    """Use one orphan branch per project inside the fixed private repository."""
    repo = validate_repo(repo)
    branch = project_branch(slug)
    default = _project_default(repo, branch)
    meta = {"repo": repo, "base": branch, "default_branch": default, "created": False,
            "project": slug}
    url = f"https://github.com/{repo}.git"
    with TemporaryDirectory(prefix="dot-project-") as tmp:
        staging = Path(tmp)
        _git(staging, "init", "--quiet", "--template=")
        listed = _git(staging, "ls-remote", "--heads", url, "refs/heads/" + branch, timeout=120)
        tip = listed.split()[0] if listed else None
        if tip and not re.fullmatch(r"[0-9a-f]{40}", tip):
            raise BridgeError("GitHub 未返回可验证的项目分支。")
        if not tip and (base_files is not None or last_sync is not None):
            raise BridgeError("已同步的项目分支已消失。请在 GitHub 核对，不会自动重建。")
        if last_sync is not None and last_sync != tip:
            if not isinstance(last_sync, str) or not re.fullmatch(r"[0-9a-f]{40}", last_sync):
                raise BridgeError("无法核实上次同步的提交，已停止同步。")
            relation = api(f"repos/{repo}/compare/{last_sync}...{tip}?per_page=1")
            if (not isinstance(relation, dict) or relation.get("status") != "ahead"
                    or (relation.get("merge_base_commit") or {}).get("sha") != last_sync):
                raise BridgeError("项目分支历史已改写，未包含上次同步的提交，请在 GitHub 核对。")
        if folder is None:
            if overwrite_remote or conflict_token is not None:
                raise BridgeError("覆盖确认只用于同步项目文件夹。")
            if not tip:
                raise BridgeError(f"项目 {slug} 还没有同步过，请先预览并同步本机文件夹。")
            if _head(repo, branch) != tip:
                raise BridgeError("项目分支在读取时发生变化，请稍后重试。")
            return dict(meta, sha=tip, project_files=None)
        source = _folder(folder)
        if _foreign_origin(source, login) and not allow_foreign_origin:
            raise BridgeError("这个文件夹的 origin 不属于本人 GitHub 账号（可能是组织或他人的代码）。"
                              "确认允许复制到个人私库后，再加 --allow-foreign-origin。尚未上传任何文件。")
        snapshot = _scan(source, staging, copy=True)
        if expected_digest is not None and snapshot["digest"] != expected_digest:
            raise BridgeError("预览后项目文件已变化，请重新预览再同步。尚未上传文件。")
        if not snapshot["count"]:
            raise BridgeError("没有可同步的文件，请核对预览清单。")

        def git(*args, **kwargs):
            return _git(staging, *args, **kwargs)

        git("add", "--force", "--all", "--", ".")
        listing = git("ls-files", "-sz", strip=False)
        local = _entries(listing, tree=False)
        remote = {}
        if tip:
            git("fetch", "--no-tags", "--depth=1", url, "refs/heads/" + branch, timeout=300)
            if git("rev-parse", "--verify", "FETCH_HEAD^{commit}") != tip:
                raise BridgeError("项目分支在读取时发生变化，请稍后重试。")
            remote = _read_tree(git, tip)
        take, conflicts = merge_overlay(local, base_files or {}, remote)
        additions = {p: local[p] for p in sorted(take + conflicts)}
        tree = _write_overlay(git, tip, remote, additions)
        adopt = (tip is not None and base_files is None and
                 local != {p: value for p, value in remote.items() if value != "040000"})
        _confirm_overlay(repo, branch, tip, snapshot["digest"], take, conflicts, adopt,
                         overwrite_remote, conflict_token)
        if tip and tree == git("rev-parse", tip + "^{tree}"):
            if _head(repo, branch) != tip:
                raise BridgeError("项目分支在读取时发生变化，请稍后重试。")
            return dict(meta, sha=tip, project_files=local, overwritten=[])
        parent = ["-p", tip] if tip else []
        sha = git("-c", "user.name=Dot Bridge", "-c", "user.email=dot-bridge@example.invalid",
                  "commit-tree", tree, *parent, "-m", f"Sync project {slug}")
        # The lease supplies an exact compare-and-swap, even on creation (empty
        # expected ref). Only a direct child of that ref, or a new root, may go out.
        expected = [tree, tip] if tip else [tree]
        if git("show", "-s", "--format=%T %P", sha).split() != expected:
            raise BridgeError("项目提交的文件树或父提交不符，已停止上传。")
        _project_default(repo, branch)
        ref = "refs/heads/" + branch
        git("-c", "http.followRedirects=false", "push", "--no-follow-tags",
            f"--force-with-lease={ref}:{tip or ''}", url, f"{sha}:{ref}", timeout=300)
        if _head(repo, branch, fresh=True) != sha:
            raise BridgeError(f"远端项目分支 {branch} 与快照不一致，任务未派发。")
        return dict(meta, sha=sha, project_files=local, overwritten=conflicts)


def prepare(repo: str, *, create: bool = False, folder: str | None = None,
            include_changes: bool = False, expected_digest: str | None = None,
            checkpoint=None) -> dict:
    """Pick a remote base or publish an isolated snapshot without touching the source."""
    repo = validate_repo(repo)
    owner, name = repo.split("/")
    if create:
        if api("user")["login"].casefold() != owner.casefold():
            raise BridgeError("仅可在当前登录的个人 GitHub 账号下新建私库。")
    else:
        info = private_repo(repo)
        if info.get("archived") or info.get("disabled") or not (info.get("permissions") or {}).get("push"):
            raise BridgeError("请选择有写权限且未归档的私有仓库。")
    if include_changes and not folder:
        raise BridgeError("选择同步本地文件时，请先指定项目文件夹。")
    source = _folder(folder) if folder and (create or include_changes) else None
    if source and not create:
        _same_origin(source, repo)

    with TemporaryDirectory(prefix="dot-snapshot-") as tmp:
        staging = Path(tmp)
        count = 0
        if source:
            _git(staging, "init", "--quiet", "--template=")
            snapshot = _scan(source, staging, copy=True)
            if expected_digest is not None and snapshot["digest"] != expected_digest:
                raise BridgeError("预览后项目文件已变化，请重新预览再同步。尚未建库或上传文件。")
            count = snapshot["count"]
        if create:
            if checkpoint:
                checkpoint()
            created = api("user/repos", method="POST",
                          data={"name": name, "private": True, "auto_init": not count})
            if checkpoint:
                if not isinstance(created, dict):
                    raise BridgeError("GitHub 未返回可核对的新仓库记录。")
                checkpoint(created)
            info = private_repo(repo)
        default = info.get("default_branch") or "main"
        if count:
            base, sha = _publish(staging, repo, default, create, checkpoint=checkpoint)
        else:
            base, sha = default, _head(repo, default, fresh=create)
            if checkpoint:
                checkpoint(info, base, sha)
        return {"repo": repo, "base": base, "sha": sha, "default_branch": default, "created": create}
