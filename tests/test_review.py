"""Offline review flow. The only git server is a temporary local fixture."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from dotbridge import review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.task = dict(repo="Team/test", issue=2, id="job1", base="snapshot/1",
                         branch="dot/job1", sha="a" * 40)
        self.project = dict(nameWithOwner="Team/test", isPrivate=True,
                            base={"target": {"oid": self.task["sha"]}}, head=None,
                            issue={"state": "OPEN", "comments": {"nodes": []}},
                            pullRequests={"nodes": []})
        gh = patch.object(review, "gh", return_value="+example\n")
        self.gh = gh.start()
        self.addCleanup(gh.stop)
        self.compare = {
            "merge_base_commit": {"sha": self.task["sha"]}, "files": [{"filename": "app.py"}],
        }
        self.compares = {}
        api = patch.object(review, "api", side_effect=self._api)
        self.api = api.start()
        self.addCleanup(api.stop)

    def _api(self, path, method="GET", data=None):
        if path == "graphql":
            self.assertEqual(data["variables"]["branch"], "dot/job1")
            self.assertEqual(data["variables"]["issue"], 2)
            self.assertTrue(data["query"].strip().startswith("query("))
            return {"data": {"viewer": {"login": "me"}, "repository": self.project}}
        self.assertEqual(method, "GET")
        self.assertTrue(path.startswith("repos/Team/test/compare/"))
        key = path.split("/compare/")[1].split("?")[0]
        return self.compares.get(key, self.compare)

    def _pr(self, head="b" * 40):
        pr = dict(number=7, state="OPEN", changedFiles=1, baseRefName=self.task["base"],
                  headRefName=self.task["branch"], baseRefOid=self.task["sha"], headRefOid=head,
                  headRepository={"nameWithOwner": self.task["repo"]})
        self.project["pullRequests"]["nodes"].append(pr)
        self.project["head"] = {"target": {"oid": head}}
        return pr

    def test_ack_and_blocked_require_trusted_actor_and_exact_task(self):
        def message(login, body):
            self.project["issue"]["comments"]["nodes"].append(
                {"author": {"login": login} if login else None, "body": body})
            return review.status(self.task)["state"]
        self.assertEqual(message("someone", "DOT-ACK job1"), "queued")
        self.assertEqual(message(None, "DOT-ACK job1"), "queued")
        self.assertEqual(message("me", "DOT-ACK job11"), "queued")
        self.assertEqual(message("me", "quote DOT-ACK job1"), "queued")
        self.assertEqual(message("Me", "DOT-ACK job1"), "working")
        self.assertEqual(message("team", "DOT-BLOCKED job1\n没有权限"), "blocked")
        self.assertEqual(message("me", "DOT-ACK job1 resumed"), "working")
        self.project["issue"]["state"] = "CLOSED"
        self.assertEqual(review.status(self.task)["state"], "closed")
        self.assertRaises(review.BridgeError, review.diff, self.task)
        self.gh.assert_not_called()

    def test_switch_account_stops_review(self):
        self.task["login"] = "different"
        self.assertRaises(review.BridgeError, review.status, self.task)
        self.gh.assert_not_called()

    def test_private_only(self):
        self.project["isPrivate"] = False
        self.assertRaises(review.BridgeError, review.status, self.task)
        self.project.update(isPrivate=True, nameWithOwner="Other/test")
        self.assertRaises(review.BridgeError, review.status, self.task)

    def test_fork_pr_not_delivery(self):
        pr = self._pr()
        self.project["head"] = None
        pr["headRepository"]["nameWithOwner"] = "Other/test"
        result = review.status(self.task)
        self.assertEqual(result["state"], "queued")
        self.assertIsNone(result["pr_number"])
        self.project["head"] = self.project["base"]
        self.assertEqual(review.status(self.task)["state"], "working")

    def test_base_or_lineage_change_blocks_delivery(self):
        pr = self._pr()
        for key, value, code in (("baseRefName", "main", "retargeted"),
                                 ("headRefOid", "d" * 40, "head_moved")):
            with patch.dict(pr, {key: value}):
                result = review.status(self.task)
                self.assertEqual((result["state"], result["blocked_by"]), ("changed", code))
                self.assertRaises(review.BridgeError, review.diff, self.task)
        self.compare["merge_base_commit"]["sha"] = "b" * 40
        result = review.status(self.task)
        self.assertEqual((result["state"], result["blocked_by"]), ("changed", "lineage"))
        self.assertRaises(review.BridgeError, review.checkout, self.task, "unused")

    def test_advancing_target_branch_is_only_a_warning(self):
        """Seven tasks share one start commit. Merging one must not block the other six."""
        start, merged_tip = self.task["sha"], "e" * 40
        pr = self._pr()
        self.project["base"]["target"]["oid"] = merged_tip
        pr["baseRefOid"] = merged_tip
        self.compares[f"{start}...{merged_tip}"] = {"status": "ahead"}
        self.compares[f"{merged_tip}...{pr['headRefOid']}"] = {
            "merge_base_commit": {"sha": start}, "files": [{"filename": "app.py"}]}
        result = review.status(self.task)
        self.assertEqual(result["state"], "open")
        self.assertIsNone(result["blocked_by"])
        self.assertEqual(result["warnings"], ["base_advanced"])
        self.assertEqual(result["files"], ["app.py"])
        self.assertTrue(result["files_complete"])
        self.assertEqual(review.diff(self.task), "+example\n")
        self.assertEqual(self.gh.call_args.args[0][1],
                         f"repos/Team/test/compare/{merged_tip}...{pr['headRefOid']}")

    def test_queued_task_survives_advancing_base(self):
        start, tip = self.task["sha"], "e" * 40
        self.project["base"]["target"]["oid"] = tip
        self.compares[f"{start}...{tip}"] = {"status": "ahead"}
        result = review.status(self.task)
        self.assertEqual((result["state"], result["warnings"]), ("queued", ["base_advanced"]))

    def test_rewritten_or_deleted_target_branch_blocks(self):
        start, tip = self.task["sha"], "e" * 40
        self._pr()
        self.project["base"]["target"]["oid"] = tip
        for relation in ("diverged", "behind"):
            self.compares[f"{start}...{tip}"] = {"status": relation}
            result = review.status(self.task)
            self.assertEqual((result["state"], result["blocked_by"]), ("changed", "base_rewritten"))
            self.assertRaises(review.BridgeError, review.diff, self.task)
        self.project["base"] = None
        self.assertEqual(review.status(self.task)["blocked_by"], "base_missing")

    def test_rebase_onto_newer_base_warns_and_diffs_own_changes(self):
        start, tip = self.task["sha"], "e" * 40
        pr = self._pr()
        self.project["base"]["target"]["oid"] = tip
        self.compares[f"{start}...{tip}"] = {"status": "ahead"}
        self.compares[f"{start}...{pr['headRefOid']}"] = {
            "merge_base_commit": {"sha": start},
            "files": [{"filename": "other-task.py"}, {"filename": "app.py"}]}
        self.compares[f"{tip}...{pr['headRefOid']}"] = {
            "merge_base_commit": {"sha": tip}, "files": [{"filename": "app.py"}]}
        # The PR's baseRefOid may still name the old commit after a rebase.
        for reported in (tip, start, "c" * 40, None):
            with self.subTest(baseRefOid=reported):
                pr["baseRefOid"] = reported
                result = review.status(self.task)
                self.assertEqual(result["state"], "open")
                self.assertEqual(result["warnings"], ["base_advanced", "rebased_onto_newer_base"])
                self.assertEqual(result["files"], ["app.py"])
                self.assertTrue(result["files_complete"])
                self.assertEqual(result["diff_base"], tip)
                review.diff(self.task)
                self.assertEqual(self.gh.call_args.args[0][1],
                                 f"repos/Team/test/compare/{tip}...{pr['headRefOid']}")

    def test_unverified_comparison_never_falls_back_to_dispatch_commit(self):
        pr = self._pr()
        start, tip, head = self.task["sha"], "e" * 40, pr["headRefOid"]
        self.project["base"]["target"]["oid"] = tip
        self.compares[f"{start}...{tip}"] = {"status": "ahead"}
        for comparison in ({}, {"merge_base_commit": {"sha": head}, "files": []},
                           {"merge_base_commit": {"sha": tip}, "files": [{}]},
                           {"merge_base_commit": {"sha": tip},
                            "files": [{"filename": "extra.py"}, {"filename": "app.py"}]}):
            with self.subTest(comparison=comparison):
                self.compares[f"{tip}...{head}"] = comparison
                result = review.status(self.task)
                self.assertEqual((result["state"], result["blocked_by"]), ("changed", "diff_unverified"))
                self.assertIsNone(result["diff_base"])
                self.assertEqual(result["files"], [])
                self.assertFalse(result["files_complete"])
                self.assertRaises(review.BridgeError, review.diff, self.task)
                self.assertRaises(review.BridgeError, review.checkout, self.task, "unused")
        self.gh.assert_not_called()

    def test_file_list_cap_warns_but_preserves_verified_diff(self):
        self._pr()["changedFiles"] = 301
        self.compare["files"] = [{"filename": str(i)} for i in range(300)]
        result = review.status(self.task)
        self.assertEqual(result["state"], "open")
        self.assertFalse(result["files_complete"])
        self.assertEqual(result["warnings"], ["files_truncated"])
        self.assertEqual(review.diff(self.task), "+example\n")

    def test_finished_pr_uses_historical_base_even_after_branch_deletion(self):
        pr = self._pr()
        self.project.update(head=None, base=None)
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                pr.update(state=state, baseRefOid=self.task["sha"])
                self.assertEqual(review.status(self.task)["state"], state.lower())
                self.assertEqual(review.diff(self.task), "+example\n")
                for unavailable in (None, pr["headRefOid"]):
                    pr["baseRefOid"] = unavailable
                    result = review.status(self.task)
                    self.assertEqual(result["state"], state.lower())
                    self.assertIsNone(result["blocked_by"])
                    self.assertIsNone(result["diff_base"])
                    self.assertFalse(result["files_complete"])
                    self.assertIn("无法核实", result["message"])
                    self.assertRaises(review.BridgeError, review.diff, self.task)

    def test_batched_progress_uses_one_request(self):
        tasks = [dict(self.task, id=f"job{n}", issue=n + 2, branch=f"dot/job{n}") for n in range(3)]
        nodes = {
            "t0": dict(nameWithOwner="Team/test", isPrivate=True, head=None,
                       issue={"state": "OPEN", "comments": {"nodes": []}}, pullRequests={"nodes": [
                           dict(number=9, state="OPEN", baseRefName=self.task["base"], headRefName="dot/job0",
                                headRepository={"nameWithOwner": "Team/test"})]}),
            "t1": dict(nameWithOwner="Team/test", isPrivate=True, head=None,
                       issue={"state": "OPEN", "comments": {"nodes": [
                           {"author": {"login": "me"}, "body": "DOT-ACK job1"}]}},
                       pullRequests={"nodes": []}),
            "t2": dict(nameWithOwner="Team/test", isPrivate=True, head=None,
                       issue={"state": "OPEN", "comments": {"nodes": []}}, pullRequests={"nodes": [
                           dict(number=11, state="MERGED", baseRefName=self.task["base"], headRefName="dot/job2",
                                headRepository={"nameWithOwner": "Team/test"})]}),
        }
        with patch.object(review, "api", return_value={"data": dict(viewer={"login": "me"}, **nodes)}) as api:
            found = review.progress_many(tasks)
        api.assert_called_once()
        self.assertEqual({k: v["state"] for k, v in found.items()},
                         {"job0": "open", "job1": "working", "job2": "merged"})
        self.assertEqual(found["job0"]["pr_url"], "https://github.com/Team/test/pull/9")

    def test_pinned_diff_and_merge(self):
        pr = self._pr()
        result = review.status(self.task)
        self.assertEqual(result["state"], "open")
        self.assertEqual(result["pr_url"], "https://github.com/Team/test/pull/7")
        self.assertEqual(result["files"], ["app.py"])
        self.assertEqual(review.diff(self.task), "+example\n")
        self.assertEqual(self.gh.call_args.args[0][1],
                         f"repos/Team/test/compare/{self.task['sha']}...{pr['headRefOid']}")
        pr["state"] = "MERGED"
        self.project["head"] = None
        self.project["base"]["target"]["oid"] = "e" * 40
        self.assertEqual(review.status(self.task)["state"], "merged")

    def test_empty_closed_pr_reports_closed_but_blocks_diff_and_checkout(self):
        pr = self._pr(head=self.task["sha"])
        pr["state"] = "CLOSED"
        pr["changedFiles"] = 0
        self.project["head"] = None
        self.assertEqual(review.status(self.task)["state"], "closed")
        self.assertRaises(review.BridgeError, review.diff, self.task)
        self.assertRaises(review.BridgeError, review.checkout, self.task, "unused")

    def test_checkout_no_overwrite_and_rejects_concurrent_push(self):
        self._pr()
        with tempfile.TemporaryDirectory() as temp, patch.object(review, "_git") as git:
            self.assertRaises(review.BridgeError, review.checkout, self.task, temp)
            git.assert_not_called()
            new_dir = Path(temp) / "future"
            git.return_value = "c" * 40
            self.assertRaises(review.BridgeError, review.checkout, self.task, str(new_dir))
            self.assertFalse(new_dir.exists())
            self.assertNotIn("checkout", [c.args[1] for c in git.call_args_list])

    def _checkout_fixture(self, paths, after_checkout=None):
        """Create the PR in a bare Git index so even a Mac can store both names."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        server, dest = root / "source.git", root / "review"
        server.mkdir()
        run = review.run

        def git(*args, text=""):
            return run(["git", "-c", "core.ignorecase=false", "-c", "core.precomposeunicode=false",
                        "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                       cwd=server, input=text, env={"GIT_ALLOW_PROTOCOL": "file"})

        git("init", "--bare", "--quiet", "--template=")
        entries = []
        for name in paths:
            blob = git("hash-object", "-w", "--stdin", text=name)
            entries.append(f"100644 {blob}\t{name}\0")
        git("update-index", "-z", "--index-info", text="".join(entries))
        sha = git("commit-tree", git("write-tree"), "-m", "PR")
        git("update-ref", "refs/pull/7/head", sha)
        self.project["pullRequests"]["nodes"].clear()
        self._pr(sha)

        def local_git(command, **kwargs):
            if "fetch" in command:
                self.assertEqual(command[-2:], ["https://github.com/Team/test.git", "refs/pull/7/head"])
                command[-2] = str(server)
                kwargs["env"]["GIT_ALLOW_PROTOCOL"] = "file"
            result = run(command, **kwargs)
            if "checkout" in command and after_checkout:
                after_checkout(dest)
            return result
        return dest, local_git

    def test_checkout_refuses_ambiguous_names_before_writing_files(self):
        for paths in [("Readme.md", "README.md"), ("App", "app/main.py"),
                      ("Docs/a", "docs/b"), ("café", "cafe\u0301")]:
            with self.subTest(paths=paths):
                dest, local_git = self._checkout_fixture(paths)
                with patch.object(review, "run", side_effect=local_git) as commands, \
                        self.assertRaisesRegex(review.BridgeError, "路径冲突"):
                    review.checkout(self.task, str(dest))
                self.assertFalse(dest.exists())
                self.assertFalse(any("checkout" in c.args[0] for c in commands.call_args_list))

    def test_checkout_verifies_materialized_files_and_cleans_up_on_mismatch(self):
        for change in [lambda p: (p / "src/app").unlink(),
                       lambda p: (p / "src/app").write_text("unexpected content"),
                       lambda p: (p / "extra").write_text("extra")]:
            with self.subTest(change=change):
                dest, local_git = self._checkout_fixture(["src/app"], change)
                with patch.object(review, "run", side_effect=local_git), \
                        self.assertRaisesRegex(review.BridgeError, "审核副本"):
                    review.checkout(self.task, str(dest))
                self.assertFalse(dest.exists())

    def test_checkout_preserves_unambiguous_unicode_and_spaces(self):
        paths = [" leading space", "文档/测试 café.txt", "other/cafe\u0301.txt"]
        dest, local_git = self._checkout_fixture(paths)
        with patch.object(review, "run", side_effect=local_git):
            result = review.checkout(self.task, str(dest))
        self.assertEqual(Path(result["path"]), dest.resolve())
        for name in paths:
            self.assertEqual((dest / name).read_text(), name)

    @unittest.skipUnless(shutil.which("git"), "git needed for integration test")
    def test_real_checkout_does_not_run_filters_hooks_or_follow_symlinks(self):
        git_run = subprocess.run
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "source"
            project.mkdir()
            def git(cwd, *args):
                return git_run(["git", *args], cwd=cwd, check=True, capture_output=True,
                               text=True).stdout.strip()

            git(project, "init", "-q", "--template=")
            (project / "app.py").write_text("print('tested')\n")
            (project / "link").symlink_to("../other")
            (project / ".gitattributes").write_text("*.py filter=fixture\n")
            git(project, "add", ".")
            git(project, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                "commit", "-qm", "fixture")
            oid = git(project, "rev-parse", "HEAD")
            git(project, "update-ref", "refs/pull/7/head", oid)
            self._pr(oid)
            marker = Path(temp) / "executed"
            config = Path(temp) / "config"
            config.write_text(f'[filter "fixture"]\n smudge = touch {marker}\n[core]\n hooksPath = {temp}\n')
            hook = Path(temp) / "post-checkout"
            hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
            hook.chmod(0o700)

            def local_fetch(command, **kwargs):
                if "fetch" in command:
                    self.assertEqual(command[-2:], ["https://github.com/Team/test.git", "refs/pull/7/head"])
                    self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "https")
                    command[-2] = str(project)
                    kwargs["env"]["GIT_ALLOW_PROTOCOL"] = "file"
                return git_run(command, **kwargs)

            dest = Path(temp) / "review"
            with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config)), \
                    patch.object(subprocess, "run", side_effect=local_fetch):
                info = review.checkout(self.task, str(dest))
            self.assertEqual(Path(info["path"]), dest.resolve())
            self.assertFalse(marker.exists())
            self.assertFalse((dest / "link").is_symlink())
            self.assertEqual((dest / "app.py").read_text(), "print('tested')\n")
            self.assertEqual(git(dest, "rev-parse", "HEAD"), oid)
            self.assertEqual(git(dest, "remote"), "")
