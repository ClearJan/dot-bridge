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
        return self.compare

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
        for key, value in (("baseRefName", "main"), ("baseRefOid", "c" * 40),
                           ("headRefOid", "d" * 40)):
            with patch.dict(pr, {key: value}):
                self.assertEqual(review.status(self.task)["state"], "changed")
                self.assertRaises(review.BridgeError, review.diff, self.task)
        self.compare["merge_base_commit"]["sha"] = "b" * 40
        self.assertEqual(review.status(self.task)["state"], "changed")
        self.assertRaises(review.BridgeError, review.checkout, self.task, "unused")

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
