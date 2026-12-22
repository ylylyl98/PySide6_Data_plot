"""Audit a DPTK release candidate locally and in GitHub Actions. No writes or network calls."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

SHA = re.compile(r"[0-9a-f]{40}")


def git(repo, *args, missing_ok=False):
    # pre-push exports repository-specific variables. Do not inspect the
    # caller's index when the requested path is a different worktree.
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX"):
        env.pop(key, None)
    result = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if missing_ok and result.returncode == 1 and not result.stderr:
        return ""
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or f"Git {args[0]} failed")
    return result.stdout.decode(errors="replace").rstrip("\n")


def commit(repo, name):
    return git(repo, "rev-parse", "--verify", "--end-of-options", name + "^{commit}")


def included(repo, ancestor, tip):
    return git(repo, "merge-base", ancestor, tip) == ancestor


def inventory(repo, tip, checkouts):
    """Inspect all linked worktrees and explicitly supplied independent clones."""
    findings = []
    seen = set()
    configured = git(repo, "config", "--local", "--null", "--get-all",
                     "dptk.releaseCheckout", missing_ok=True)
    extra = [Path(path) for path in configured.split("\0") if path]
    for checkout in [repo, *checkouts, *extra]:
        roots = git(checkout, "worktree", "list", "--porcelain", "-z").split("\0")
        for line in roots:
            if not line.startswith("worktree "):
                continue
            path = Path(line[9:]).resolve()
            if path in seen:
                continue
            seen.add(path)
            head = commit(path, "HEAD")
            print(f"Local checkout {path} at {head}")
            status = git(path, "status", "--porcelain=v1", "--untracked-files=all",
                         "--ignore-submodules=none")
            if status:
                findings.append(f"Uncommitted files in {path}\n{status}")
            try:
                covered = included(repo, head, tip)
            except ValueError:
                covered = False
            if not covered:
                findings.append(f"Checkout HEAD {head} from {path} is missing or not verified")
    return findings


def check(repo, tip, base, *, ci=False, checkouts=()):
    tip, base = commit(repo, tip), commit(repo, base)
    if not included(repo, base, tip):
        raise ValueError(f"Candidate {tip} does not include base {base}")
    findings = []
    count = git(repo, "rev-list", "--count", f"{base}..{tip}")
    files = git(repo, "diff", "--name-only", "-z", base, tip).split("\0")
    files = [name for name in files if name]
    summary = [f"Candidate {tip}", f"Base {base}", f"{count} commits, {len(files)} changed paths"]
    # Only scan the new range. An explicitly requested dependency must be in
    # the candidate's ancestry, even when the source branch has been deleted.
    messages = git(repo, "log", "--format=%B%x00", f"{base}..{tip}")
    for line in messages.splitlines():
        if not line.lower().startswith("dptk-include:"):
            continue
        required = line.split(":", 1)[1].strip()
        if not SHA.fullmatch(required):
            findings.append("DPTK-Include must contain one full lowercase commit SHA")
        else:
            try:
                if included(repo, required, tip):
                    summary.append(f"Included {required}")
                    continue
            except ValueError:
                pass  # A deleted branch can leave the commit unavailable on the runner.
            findings.append(f"Missing required commit {required}")

    if ci:
        summary.append("Runner scope only. Local edits and running PC versions are not visible.")
    else:
        findings.extend(inventory(repo, tip, checkouts))
    refs = ["refs/remotes/origin/"] if ci else ["refs/heads/", "refs/remotes/"]
    branches = git(repo, "for-each-ref", "--no-merged", tip, "--sort=-committerdate", "--format=%(refname:short)", *refs)
    outstanding = [b for b in branches.splitlines()
                   if "/codex/main-check/" not in b and not b.endswith("/HEAD")]
    summary.append(f"Other branch tips outside this candidate: {len(outstanding)}. "
                   "Review for omissions or squash merges.")
    summary.extend(outstanding)
    for row in summary:
        print(row)
    if ci and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as report:
            report.write("### DPTK release inventory\n\n")
            for row in summary + findings:
                report.write("    " + row + "\n")
    for error in findings:
        print(error, file=sys.stderr)
    return 1 if findings else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", default="HEAD")
    parser.add_argument("--base", default="refs/remotes/origin/main")
    parser.add_argument("--checkout", action="append", type=Path, default=[])
    parser.add_argument("--ci", action="store_true")
    parser.add_argument("--pre-push", metavar="REMOTE")
    args = parser.parse_args()
    repo = Path.cwd()
    try:
        if args.pre_push:
            for line in sys.stdin:
                _, tip, target, _ = line.split()
                if target == "refs/heads/main" or target.startswith("refs/heads/codex/main-check/"):
                    if tip != "0" * 40 and check(repo, tip, f"refs/remotes/{args.pre_push}/main",
                                                   checkouts=args.checkout):
                        return 1
            return 0
        return check(repo, args.candidate, args.base, ci=args.ci, checkouts=args.checkout)
    except (OSError, ValueError) as exc:
        print(f"Release inventory could not be verified: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
