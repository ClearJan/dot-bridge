"""Read GitHub delivery state and inspect a pinned PR without touching the project."""

from __future__ import annotations

import os
import re
import shutil
import unicodedata
from pathlib import Path

from .common import BridgeError, api, check_portable_paths, gh, run, validate_repo


# Request only this issue, its own refs and PRs for the assigned branch. Matching
# on branch name alone would also pick up PRs from a fork with the same name.
_QUERY = """
query($owner:String!, $name:String!, $issue:Int!, $base:String!, $head:String!, $branch:String!) {
  viewer { login }
  repository(owner:$owner, name:$name) {
    nameWithOwner isPrivate
    base:ref(qualifiedName:$base) { target { oid } }
    head:ref(qualifiedName:$head) { target { oid } }
    issue(number:$issue) {
      state comments(last:100) { nodes { body author { login } } }
    }
    pullRequests(first:20, headRefName:$branch, orderBy:{field:CREATED_AT,direction:DESC}) {
      nodes {
        number state baseRefName baseRefOid headRefName headRefOid changedFiles
        headRepository { nameWithOwner }
      }
    }
  }
}
"""

_SHA = re.compile("[a-f0-9]{40}")
_COMPARE_FILE_LIMIT = 300
TERMINAL = ("merged", "closed")
WARNINGS = {
    "base_advanced": "目标分支在派单后有新提交，属于正常情况。",
    "rebased_onto_newer_base": "Dot 已把任务分支更新到较新的目标分支，差异按 PR 当前基点计算。",
    "files_truncated": "GitHub 只返回了前 300 个文件名，请在 PR 上核对完整清单。",
}
_UNVERIFIED_DIFF = "无法核实 PR 的比较基点或变更清单，已暂停查看差异和取回代码，请在 GitHub 上核对。"


def _read(task: dict) -> tuple[dict, str]:
    repo = validate_repo(task["repo"])
    owner, name = repo.split("/")
    if not re.fullmatch(r"[1-9][0-9]*", str(task["issue"])):
        raise BridgeError("任务缺少有效的 GitHub Issue 编号。")
    variables = dict(owner=owner, name=name, issue=int(task["issue"]),
                     base=f"refs/heads/{task['base']}", head=f"refs/heads/{task['branch']}",
                     branch=task["branch"])
    response = api("graphql", "POST", {"query": _QUERY, "variables": variables})
    if not response or response.get("errors"):
        raise BridgeError("GitHub 未返回完整任务信息，请检查 Issue 和仓库权限。")
    data = response.get("data") or {}
    if task.get("login") and (data.get("viewer") or {}).get("login", "").casefold() != task["login"].casefold():
        raise BridgeError("GitHub 账号已变化，请切回创建此工单的账号再操作。")
    project = data.get("repository") or {}
    if (project.get("isPrivate") is not True
            or project.get("nameWithOwner", "").lower() != repo.lower()):
        raise BridgeError("无法核实原私有仓库，可能已改名、转移或变更权限。")
    if not project.get("issue"):
        raise BridgeError("无法核实派发时创建的 Issue。")
    return project, data["viewer"]["login"]


def _signal(comments: list, actors: set[str], task_id: str) -> str | None:
    tag = re.compile(r"DOT-(ACK|BLOCKED)\s+" + re.escape(task_id) + r"(?=\s|$)")
    for item in reversed(comments):
        login = (item.get("author") or {}).get("login", "").lower()
        match = tag.match((item.get("body") or "").strip())
        if login in actors and match:
            return match.group(1)
    return None


def _compare(repo: str, base: str, head: str) -> dict:
    if not all(_SHA.fullmatch(s or "") for s in (base, head)):
        raise BridgeError("无法核实 Git 提交号。")
    result = api(f"repos/{repo}/compare/{base}...{head}?per_page=1")
    if not isinstance(result, dict):
        raise BridgeError("GitHub 未返回提交比较结果。")
    return result


def _pr_changes(comparison: dict, head: str, count: int) -> tuple[str, list[str]] | None:
    """Never present a wider lineage comparison as the PR's own changes."""
    merge = comparison.get("merge_base_commit")
    common = merge.get("sha") if isinstance(merge, dict) else None
    files = comparison.get("files")
    if (not isinstance(common, str) or not _SHA.fullmatch(common) or common == head
            or type(count) is not int or count <= 0 or not isinstance(files, list)
            or len(files) != min(count, _COMPARE_FILE_LIMIT)
            or any(not isinstance(f, dict) or not isinstance(f.get("filename"), str)
                   or not f["filename"] for f in files)):
        return None
    return common, [f["filename"] for f in files]


def status(task: dict) -> dict:
    """Report progress separately from integrity.

    A target branch that merely moves forward is a warning. Deleted or rewritten
    history, a retargeted PR or a branch that does not contain the ticket's start
    commit block delivery.
    """
    project, viewer = _read(task)
    repo, initial = task["repo"], task["sha"]
    base = (project["base"] or {}).get("target") or {}
    head = (project["head"] or {}).get("target") or {}
    issue = project["issue"]
    result = {"pr_url": None, "pr_number": None, "head_sha": head.get("oid"), "files": [],
              "base_sha": base.get("oid"), "issue_state": issue["state"],
              "diff_base": None, "warnings": [], "blocked_by": None}

    def outcome(state, message):
        notes = [WARNINGS[w] for w in result["warnings"]]
        return dict(result, state=state, message=" ".join([message, *notes]))

    def blocked(code, message):
        result["blocked_by"] = code
        return outcome("changed", message)

    requests = [p for p in project["pullRequests"]["nodes"]
                if p["headRefName"] == task["branch"] and
                (p.get("headRepository") or {}).get("nameWithOwner", "").lower() == repo.lower()]
    pr = requests[0] if requests else None
    if pr and pr["baseRefName"] != task["base"]:
        return blocked("retargeted", "同名分支的 PR 指向其他目标分支，请在 GitHub 核对。")
    if pr:
        result.update(pr_number=pr["number"], pr_url=f"https://github.com/{repo}/pull/{pr['number']}",
                      head_sha=pr["headRefOid"])
        if pr["state"] == "OPEN" and head.get("oid") != pr["headRefOid"]:
            return blocked("head_moved", "PR 的源分支已变化或不可用，请稍后重新核对。")

    # The target branch only matters while work is still pending or under review.
    tip = base.get("oid")
    if not pr or pr["state"] == "OPEN":
        if not tip:
            return blocked("base_missing", "目标分支已被删除，请在 GitHub 核对。")
        if tip != initial:
            relation = _compare(repo, initial, tip).get("status")
            if relation != "ahead":
                return blocked("base_rewritten", "目标分支的历史已被改写，不再包含派单起点，请人工核对。")
            result["warnings"].append("base_advanced")

    sha = result["head_sha"]
    lineage = None
    if sha and sha != initial:
        lineage = _compare(repo, initial, sha)
        if (lineage.get("merge_base_commit") or {}).get("sha") != initial:
            return blocked("lineage", "派发时的提交不是当前分支的祖先，请人工核对。")
        if not pr:
            result["files"] = [f["filename"] for f in lineage.get("files", [])]
            result["diff_base"] = initial
    if pr and lineage:
        # An open PR's baseRefOid can lag the actual target after a rebase.
        # A finished PR instead needs its historical base, even if the ref is gone.
        pr_base = tip if pr["state"] == "OPEN" else pr.get("baseRefOid")
        if _SHA.fullmatch(pr_base or "") and pr_base != sha:
            own = lineage if pr_base == initial else _compare(repo, pr_base, sha)
            changes = _pr_changes(own, sha, pr["changedFiles"])
            if changes:
                merge_base, result["files"] = changes
                result["diff_base"] = pr_base
                if merge_base != initial:
                    result["warnings"].append("rebased_onto_newer_base")
                if pr["changedFiles"] > _COMPARE_FILE_LIMIT:
                    result["warnings"].append("files_truncated")
    if pr:
        result["files_complete"] = bool(result["diff_base"]) and len(result["files"]) == pr["changedFiles"]
        if pr["state"] in ("MERGED", "CLOSED"):
            message = "GitHub 显示 PR 已合并。" if pr["state"] == "MERGED" else "PR 已关闭，未合并。"
            if not result["diff_base"]:
                message += _UNVERIFIED_DIFF
            return outcome(pr["state"].lower(), message)
        if not sha or sha == initial:
            return blocked("empty_pr", "未找到可核对的 PR 变更。")
        if not result["diff_base"]:
            return blocked("diff_unverified", _UNVERIFIED_DIFF)
        return outcome("open", f"PR 已提交，等待审核。共修改 {pr['changedFiles']} 个文件。")

    if issue["state"] == "CLOSED":
        return outcome("closed", "Issue 已关闭，未找到匹配的 PR。")
    actors = {viewer.lower(), repo.split("/")[0].lower()}
    signal = _signal(issue["comments"]["nodes"], actors, task["id"])
    if signal == "BLOCKED":
        return outcome("blocked", "任务受阻，请查看 Issue 中的最新说明。")
    if signal == "ACK":
        return outcome("working", "已收到任务确认，尚未创建 PR。")
    if sha:
        return outcome("working", "已发现任务分支，尚未创建 PR。")
    return outcome("queued", "Issue 已创建，尚未收到 Dot 的接单确认。")


# ---------------------------------------------------------------------------
# Shared batch transport. Progress reports alone never authorize redispatch.

_PROGRESS_FIELDS = """
    issue(number:$i{n}) {{ state comments(last:100) {{ nodes {{ body author {{ login }} }} }} }}
    head:ref(qualifiedName:$h{n}) {{ target {{ oid }} }}
    pullRequests(first:20, headRefName:$b{n}, orderBy:{{field:CREATED_AT,direction:DESC}}) {{
      nodes {{ number state baseRefName headRefName headRepository {{ nameWithOwner }} }}
    }}
"""


_CLOSED_FIELDS = """
    issue(number:$i{n}) {{ number state }}
    base:ref(qualifiedName:$r{n}) {{ target {{ oid }} }}
    head:ref(qualifiedName:$h{n}) {{ target {{ oid }} }}
    pullRequests(first:20, headRefName:$b{n}, orderBy:{{field:CREATED_AT,direction:DESC}}) {{
      pageInfo {{ hasNextPage }}
      nodes {{ number state baseRefName headRefName headRefOid headRepository {{ nameWithOwner }} }}
    }}
"""


def _batch(items: list[dict], *, closed: bool) -> tuple[str, list]:
    fields = _CLOSED_FIELDS if closed else _PROGRESS_FIELDS
    params, blocks, variables = [], [], {}
    for n, task in enumerate(items):
        owner, name = validate_repo(task["repo"]).split("/")
        if not re.fullmatch(r"[1-9][0-9]*", str(task.get("issue"))):
            raise BridgeError("任务缺少有效的 GitHub Issue 编号。")
        params.append(f"$o{n}:String!, $n{n}:String!, $i{n}:Int!, $h{n}:String!, $b{n}:String!")
        variables.update({f"o{n}": owner, f"n{n}": name, f"i{n}": int(task["issue"]),
                          f"h{n}": f"refs/heads/{task['branch']}", f"b{n}": task["branch"]})
        if closed:
            params.append(f"$r{n}:String!")
            variables[f"r{n}"] = f"refs/heads/{task['base']}"
        blocks.append(f"  t{n}:repository(owner:$o{n}, name:$n{n}) {{ nameWithOwner isPrivate"
                      + fields.format(n=n) + "  }")
    query = "query(" + ", ".join(params) + ") {\n  viewer { login }\n" + "\n".join(blocks) + "\n}"
    response = api("graphql", "POST", {"query": query, "variables": variables})
    if not response or response.get("errors"):
        raise BridgeError("GitHub 未返回完整任务信息，请检查网络和仓库权限。")
    data = response.get("data") or {}
    viewer = (data.get("viewer") or {}).get("login", "")
    projects = []
    for n, task in enumerate(items):
        repo = task["repo"]
        if task.get("login") and viewer.casefold() != task["login"].casefold():
            raise BridgeError("GitHub 账号已变化，请切回创建这些工单的账号再操作。")
        project = data.get(f"t{n}") or {}
        if (project.get("isPrivate") is not True
                or project.get("nameWithOwner", "").lower() != repo.lower() or not project.get("issue")):
            project = None
        projects.append(project)
    return viewer, projects


def _closed_state(task: dict, project: dict | None, ancestry: dict) -> str | None:
    """Reuse an unchanged proof, stop on an incomplete read, recheck changed refs in full."""
    if not project:
        return "unknown"
    issue = project["issue"]
    pulls = project["pullRequests"]
    if (issue["number"] != task["issue"] or issue["state"] not in ("OPEN", "CLOSED")
            or pulls["pageInfo"]["hasNextPage"] is not False):
        return "unknown"
    prs = [pr for pr in pulls["nodes"] if pr["headRefName"] == task["branch"]
           and (pr.get("headRepository") or {}).get("nameWithOwner", "").lower() == task["repo"].lower()]
    if prs:
        pr = prs[0]
        # An old PR can be reopened after a newer PR for the same branch was closed.
        if any(p["state"] == "OPEN" for p in prs[1:]):
            return "unknown"
        if pr["state"] == "CLOSED" and task.get("issue_state") == "CLOSED" and issue["state"] == "OPEN":
            return "unknown"
        # A finished PR is pinned to its head commit, not to either live ref.
        if (pr["state"] == "CLOSED" and pr["number"] == task.get("pr_number")
                and pr["baseRefName"] == task["base"] and _SHA.fullmatch(pr["headRefOid"])
                and pr["headRefOid"] == task.get("head_sha")):
            return "closed"
    elif issue["state"] == "CLOSED" and task.get("pr_number") is None:
        # Issue-only closures still require the original branch ancestry checks.
        base = project["base"]["target"]["oid"] if project["base"] else None
        head = project["head"]["target"]["oid"] if project["head"] else None
        if not base or head != task.get("head_sha"):
            return None
        # The saved base already contains the ticket's start. Share an immutable
        # comparison across tickets if that base has moved since the last check.
        previous = task.get("base_sha") or task["sha"]
        if base == previous:
            return "closed"
        key = (task["repo"], previous, base)
        if key not in ancestry:
            comparison = _compare(*key)
            ancestry[key] = (comparison.get("status") == "ahead"
                             and (comparison.get("merge_base_commit") or {}).get("sha") == previous)
        if ancestry[key]:
            return "closed"
    return None


def recheck_closed(items: list[dict]) -> dict:
    """Batch just the live evidence needed for previously verified closed tickets."""
    if not items:
        return {}
    _, projects = _batch(items, closed=True)
    ancestry = {}
    return {task["id"]: _closed_state(task, project, ancestry) for task, project in zip(items, projects)}


def progress_many(items: list[dict]) -> dict:
    """Return {task_id: {state, pr_url, pr_number}} for many tasks in a single request."""
    if not items:
        return {}
    viewer, projects = _batch(items, closed=False)
    found = {}
    for task, project in zip(items, projects):
        repo = task["repo"]
        if not project:
            found[task["id"]] = dict(state="unknown", pr_url=None, pr_number=None)
            continue
        prs = [p for p in project["pullRequests"]["nodes"]
               if p["headRefName"] == task["branch"] and p["baseRefName"] == task["base"]
               and (p.get("headRepository") or {}).get("nameWithOwner", "").lower() == repo.lower()]
        pr = prs[0] if prs else None
        info = dict(pr_url=None, pr_number=None)
        if pr:
            info.update(pr_number=pr["number"], pr_url=f"https://github.com/{repo}/pull/{pr['number']}")
            info["state"] = {"MERGED": "merged", "CLOSED": "closed"}.get(pr["state"], "open")
        elif project["issue"]["state"] == "CLOSED":
            info["state"] = "closed"
        else:
            signal = _signal(project["issue"]["comments"]["nodes"],
                             {viewer.lower(), repo.split("/")[0].lower()}, task["id"])
            info["state"] = ("blocked" if signal == "BLOCKED" else "working"
                             if signal == "ACK" or (project.get("head") or {}).get("target") else "queued")
        found[task["id"]] = info
    return found


def _delivery(task):
    result = status(task)
    if (result["blocked_by"] or result["state"] not in ("open", "merged", "closed")
            or not result["pr_number"] or not result["head_sha"] or not result["diff_base"]
            or result["head_sha"] == task["sha"]):
        raise BridgeError("未找到可核对的 PR 变更。" if result["head_sha"] == task["sha"]
                          else result["message"])
    return result


def diff(task: dict) -> str:
    """Compare immutable commit IDs so later pushes cannot replace the diff."""
    result = _delivery(task)
    sha, base = result["head_sha"], result["diff_base"]
    endpoint = f"repos/{task['repo']}/compare/{base}...{sha}"
    return gh(["api", endpoint, "--hostname", "github.com",
               "-H", "Accept: application/vnd.github.diff"], strip=False)


def _git(path: Path, *args: str) -> str:
    # common.run strips inherited Git configuration and disables hooks.
    return run(["git", "-c", "core.symlinks=false", "-c", "submodule.recurse=false",
                "-c", "fetch.fsckObjects=true", *args], cwd=path,
               env={"GIT_ATTR_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "https"}, input="")


def _checkout_tree(path: Path, sha: str) -> dict[str, bool]:
    """Check all names before Git materializes any PR files, including parent directories."""
    entries = {}
    for row in _git(path, "ls-tree", "-rtz", sha).split("\0"):
        if not row:
            continue
        meta, name = row.split("\t", 1)
        if "\ufffd" in name or "\n" in name or name in entries:
            raise BridgeError("无法无损核对 PR 路径，已停止创建审核副本。")
        # Gitlinks become empty directories. With core.symlinks=false, links are plain files.
        entries[name] = meta.startswith(("040000 ", "160000 "))
    check_portable_paths(entries)
    return {unicodedata.normalize("NFD", name): is_dir for name, is_dir in entries.items()}


def _verify_checkout(path: Path, sha: str, expected: dict[str, bool]):
    """Git can report success when two names end up sharing one on-disk entry."""
    problem = "审核副本的文件或目录与 PR 不符，无法完整取回，请在 GitHub 上核对。"
    pending = [path]
    while pending:
        folder = pending.pop()
        with os.scandir(folder) as items:
            for item in items:
                if folder == path and item.name == ".git":
                    continue
                child = folder / item.name
                key = unicodedata.normalize("NFD", str(child.relative_to(path)))
                is_dir = item.is_dir(follow_symlinks=False)
                if expected.pop(key, None) != is_dir:
                    raise BridgeError(problem)
                if is_dir:
                    pending.append(child)
                elif not item.is_file(follow_symlinks=False):
                    raise BridgeError(problem)
    if (expected or _git(path, "rev-parse", "HEAD") != sha
            or _git(path, "diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all",
                    "--name-only", "-z", sha, "--")):
        raise BridgeError(problem)


def checkout(task: dict, destination: str) -> dict:
    """Fetch the verified PR into a new, detached repository with no push remote."""
    result = _delivery(task)
    target = Path(destination).expanduser()
    if target.is_symlink():
        raise BridgeError("请指定新的审核目录，不能使用符号链接。")
    path = target.resolve()
    if ".git" in (part.lower() for part in path.parts):
        raise BridgeError("不能在 Git 元数据目录中创建审核副本。")
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=False)
    except OSError as err:
        raise BridgeError("请指定可写且尚不存在的新审核目录。") from err
    try:
        _git(path, "init", "--quiet", "--template=")
        _git(path, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules",
             f"https://github.com/{task['repo']}.git", f"refs/pull/{result['pr_number']}/head")
        if _git(path, "rev-parse", "FETCH_HEAD") != result["head_sha"]:
            raise BridgeError("拉取时 PR 已更新，请重新查看差异后再试。")
        expected = _checkout_tree(path, result["head_sha"])
        _git(path, "checkout", "--quiet", "--no-recurse-submodules", "--detach", result["head_sha"])
        _verify_checkout(path, result["head_sha"], expected)
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)
        raise
    return dict(result, path=str(path),
                message="已创建独立审核副本（detached HEAD，无推送远端），未执行项目代码或合并。文件可以修改，但不会自动推送。")
