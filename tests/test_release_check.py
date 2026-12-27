"""Real Git repositories exercise the same release checks as the Windows runner."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_check.py"


class ReleaseCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "working copy"
        self.repo.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GITHUB_STEP_SUMMARY=str(self.root / "summary"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.base = self.commit("base")
        self.git("update-ref", "refs/remotes/origin/main", self.base)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env, text=True).strip()

    def commit(self, message):
        self.git("commit", "--allow-empty", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def check(self, *args, status=0, stdin=""):
        run = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.repo, env=self.env,
                             capture_output=True, text=True, input=stdin)
        self.assertEqual(run.returncode, status, run.stdout + run.stderr)
        return run.stdout + run.stderr

    def test_candidate_and_declared_commits(self):
        first = self.commit("feature")
        last = self.commit("include feature\n\nDPTK-Include: " + first)
        self.check("--ci")
        report = (self.root / "summary").read_text(encoding="utf-8")
        self.assertIn(last, report)
        self.assertIn("Included " + first, report)
        self.git("update-ref", "refs/remotes/origin/main", last)
        self.check("--ci", "--candidate", first, status=1)

    def test_unmerged_ref_warns_but_required_commit_blocks(self):
        self.git("switch", "-qc", "feature")
        feature = self.commit("work")
        self.git("update-ref", "refs/remotes/origin/feature", feature)
        self.git("switch", "-q", "main")
        self.assertIn("origin/feature", self.check("--ci"))
        self.commit("release\n\nDPTK-Include: " + feature)
        self.assertIn("Missing required commit", self.check("--ci", status=1))

    def test_malformed_dependency_and_missing_base_fail(self):
        self.check("--ci", "--base", "missing", status=1)
        self.commit("release\n\nDPTK-Include: incomplete")
        self.check("--ci", status=1)

    def test_linked_worktree_and_separate_checkout(self):
        linked = self.root / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked), self.base)
        self.check()
        (linked / "not-pushed").write_text("pending", encoding="utf-8")
        self.assertIn("not-pushed", self.check(status=1))
        self.assertNotIn("not-pushed", self.check("--ci"))
        (linked / "not-pushed").unlink()
        other = self.root / "other clone"
        self.git("clone", "-q", str(self.repo), str(other))
        self.check("--checkout", str(other))
        (other / "pending").write_text("pending", encoding="utf-8")
        self.check("--checkout", str(other), status=1)
        self.git("config", "--local", "--add", "dptk.releaseCheckout", str(other))
        line = f"HEAD {self.base} refs/heads/main {self.base}\n"
        self.assertIn("pending", self.check("--pre-push", "origin", stdin=line, status=1))
        self.check("--ci")

    def test_message_without_final_newline(self):
        # GitHub-created commits can end immediately after the trailer.
        tree = self.git("rev-parse", "HEAD^{tree}")
        candidate = subprocess.check_output(
            ["git", "commit-tree", tree, "-p", self.base], cwd=self.repo, env=self.env,
            text=True, input="release\n\nDPTK-Include: " + self.base,
        ).strip()
        self.assertIn("Included " + self.base, self.check("--ci", "--candidate", candidate))

    def test_unavailable_dependency_blocks(self):
        self.commit("release\n\nDPTK-Include: " + "1" * 40)
        self.assertIn("Missing required commit", self.check("--ci", status=1))

    def test_unpushed_worktree_head(self):
        linked = self.root / "linked"
        self.git("worktree", "add", "-q", "-b", "local", str(linked))
        self.git("-C", str(linked), "commit", "--allow-empty", "-qm", "local only")
        self.assertIn("Checkout HEAD", self.check(status=1))

    def test_hook_staged_unstaged_untracked_and_scope(self):
        def push(ref, status):
            line = f"refs/heads/main {self.base} refs/heads/{ref} {self.base}\n"
            return self.check("--pre-push", "origin", status=status, stdin=line)

        push("main", 0)
        path = self.repo / "pending"
        path.write_text("new", encoding="utf-8")
        push("feature", 0)
        self.assertIn("?? pending", push("codex/main-check/test", 1))
        self.git("add", "pending")
        self.assertIn("A  pending", push("main", 1))
        path.write_text("edited", encoding="utf-8")
        self.assertIn("AM pending", push("main", 1))
        self.assertEqual(path.read_text(encoding="utf-8"), "edited")


if __name__ == "__main__":
    unittest.main()
