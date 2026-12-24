"""Read GitHub delivery state and inspect a pinned PR without touching the project."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .common import BridgeError, api, gh, run, validate_repo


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
        match = tag.match(item["body"].strip())
        if login in actors and match:
            return match.group(1)
    return None


def status(task: dict) -> dict:
    """Report change provenance separately from GitHub's workflow state."""
    project, viewer = _read(task)
    repo, initial = task["repo"], task["sha"]
    base = (project["base"] or {}).get("target") or {}
    head = (project["head"] or {}).get("target") or {}
    issue = project["issue"]
    result = {"pr_url": None, "pr_number": None, "head_sha": head.get("oid"), "files": []}

    def outcome(state, message):
        return dict(result, state=state, message=message)

    requests = [p for p in project["pullRequests"]["nodes"]
                if p["headRefName"] == task["branch"] and
                (p.get("headRepository") or {}).get("nameWithOwner", "").lower() == repo.lower()]
    pr = requests[0] if requests else None
    if pr and pr["baseRefName"] != task["base"]:
        return outcome("changed", "同名分支的 PR 指向其他目标分支，请在 GitHub 核对。")
    if pr:
        result.update(pr_number=pr["number"], pr_url=f"https://github.com/{repo}/pull/{pr['number']}",
                      head_sha=pr["headRefOid"])
        if pr["baseRefOid"] != initial:
            return outcome("changed", "PR 的基准提交与派发时不同，请先审核差异。")
        if pr["state"] == "OPEN" and head.get("oid") != pr["headRefOid"]:
            return outcome("changed", "PR 的源分支已变化或不可用，请稍后重新核对。")
    if (not pr or pr["state"] == "OPEN") and base.get("oid") != initial:
        return outcome("changed", "目标分支已变化或被删除，请核对基准提交。")

    sha = result["head_sha"]
    if sha and sha != initial:
        if not all(re.fullmatch("[a-f0-9]{40}", s) for s in (initial, sha)):
            raise BridgeError("无法核实 Git 提交号。")
        comparison = api(f"repos/{repo}/compare/{initial}...{sha}?per_page=1")
        if (comparison.get("merge_base_commit") or {}).get("sha") != initial:
            return outcome("changed", "派发时的提交不是当前分支的祖先，请人工核对。")
        result["files"] = [f["filename"] for f in comparison.get("files", [])]
    if pr:
        result["files_complete"] = len(result["files"]) == pr["changedFiles"]
        if pr["state"] == "MERGED":
            return outcome("merged", "GitHub 显示 PR 已合并。")
        if pr["state"] == "CLOSED":
            return outcome("closed", "PR 已关闭，未合并。")
        if not sha or sha == initial:
            return outcome("changed", "未找到可核对的 PR 变更。")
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


def _delivery(task):
    result = status(task)
    if not (result["state"] in ("open", "merged", "closed")
            and result["pr_number"] and result["head_sha"]):
        raise BridgeError(result["message"])
    return result


def diff(task: dict) -> str:
    """Compare immutable commit IDs so later pushes cannot replace the diff."""
    sha = _delivery(task)["head_sha"]
    endpoint = f"repos/{task['repo']}/compare/{task['sha']}...{sha}"
    return gh(["api", endpoint, "--hostname", "github.com",
               "-H", "Accept: application/vnd.github.diff"], strip=False)


def _git(path: Path, *args: str) -> str:
    # common.run strips inherited Git configuration and disables hooks.
    return run(["git", "-c", "core.symlinks=false", "-c", "submodule.recurse=false",
                "-c", "fetch.fsckObjects=true", *args], cwd=path,
               env={"GIT_ATTR_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "https"}, input="")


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
        _git(path, "checkout", "--quiet", "--no-recurse-submodules", "--detach", result["head_sha"])
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)
        raise
    return dict(result, path=str(path), message="已创建独立审核副本，未执行项目代码或合并。")
