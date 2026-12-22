# DPTK release checklist

Use this checklist for both direct pushes and pull requests. It does not grant permission to publish or restart an application.

## Before a push

1. Identify each development checkout, linked worktree, taskbar shortcut target, running application and report publisher involved in this release. Include standalone clones on other PCs. A single `git worktree list` cannot find them all.
2. Fetch the configured remote. In each relevant checkout record the path, branch, HEAD and results of these read-only checks. Replace `origin` if the remote has another name.

   ```sh
   git worktree list --porcelain
   git status --short --branch --untracked-files=all
   git diff --stat
   git diff --cached --stat
   git branch -vv
   git log --oneline origin/main..HEAD
   git log --oneline HEAD..origin/main
   ```

3. Account for every changed path and local-only commit in scope. Compare the local edits against their original base and the release candidate. Compare untracked files separately. Classify each item using the following list.
   - Included in the candidate, with commit and test evidence.
   - Already present through another implementation, with a matching test.
   - Intentionally local, with a reason. Keep machine configuration, credentials, logs and measurement data private.
   - Outstanding, with the checkout, path, responsible person and next action.
4. Resolve unexplained omissions before calling the release complete. Stage only reviewed paths. Preserve other people's work. Check staged changes and run the affected tests.

## Automated inventory

Run from a full checkout after fetching all relevant branches. The default base
is `refs/remotes/origin/main`. Use `--base refs/remotes/REMOTE/main` for a
different remote. The script reads local Git state without fetching or editing files.

```sh
python scripts/release_check.py
python scripts/release_check.py --checkout "/path/to/another DPTK clone"
```

All linked worktrees and supplied clones must be clean, with each checked-out
commit reachable from the candidate. Missing or inaccessible clones fail the
check. Resolve outstanding changes before releasing from that checkout. Keep
unrelated work safe. For PCs outside this filesystem, inspect the original
checkout on each PC and record the result separately.

To include another clone on every local run, use
`git config --local --add dptk.releaseCheckout "/absolute/path/to/clone"`.
To enable the optional pre-push check in a trusted clone with no other hooks,
use `git config --local core.hooksPath .githooks`. It checks pushes to
`main` and `codex/main-check/*` using the remote's last fetched main.
Preserve existing hook setups by integrating the script manually instead.
The hook requires Python on PATH. GitHub cannot inspect local files.

In a release commit message, add one optional trailer per required source
commit, replacing the example with the full lowercase commit ID.

```text
DPTK-Include: 0123456789abcdef0123456789abcdef01234567
```

[Fast checks](../../.github/workflows/fast-checks.yml) verifies the base and
these trailers for new commits on candidate pushes and PR merge commits.
A missing dependency fails the job. Other unmerged branch tips are advisory
because a squash or cherry-pick changes the commit ID. Check the actual code
and tests in these cases. Ancestry alone cannot detect a later revert.
See the Actions job summary for the inventory. Use the
[direct push procedure](development.md#smoke-checks-and-ci-scope) to check
the exact candidate before updating main.

## Publish and verify

Follow the repository's current AGENTS.md. For the direct route, test the exact candidate on its main-check branch, verify the required checks, then fast-forward main to that same commit. If main moves, integrate and retest. Never force-push. Verify the remote SHA and repeat the inventory after pushing.

Record the following separately for each relevant PC. Use commit IDs and the actual process source or build evidence. An app version string or the current disk HEAD cannot establish what a running process loaded.

| PC | Remote main | Shortcut and target HEAD | Running frontend | Running publisher | Outstanding items |
| --- | --- | --- | --- | --- | --- |
| | | | | | |

An existing DPTK window can be activated without updating. A modified checkout can skip the update. Keep active acquisition running. Record a pending cold-start verification when applicable. For NAS changes verify a real report revision, the image and DAT links, and the previous revision's history after deployment.
