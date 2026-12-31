"""Tests for Alice's pre-push hook, which refuses pushes that change CI workflow files, pushes
during an unfinished merge, and pushes to an issue's branch once a person stopped her on it."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "alice/pre-push"
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Alice", "GIT_AUTHOR_EMAIL": "alice@example.test",
    "GIT_COMMITTER_NAME": "Alice", "GIT_COMMITTER_EMAIL": "alice@example.test",
}


def git(directory, *arguments):
    """Runs git in a test repository; returns the completed process without raising."""
    return subprocess.run(["git", "-C", str(directory), *arguments], capture_output=True,
                          text=True, check=False)


def commit_file(directory, path, content):
    """Writes a file and commits it."""
    (directory / path).parent.mkdir(parents=True, exist_ok=True)
    (directory / path).write_text(content)
    git(directory, "add", path)
    assert git(directory, "commit", "--quiet", "-m", f"change {path}").returncode == 0


# Stands in for `gh api repos/<repo>/issues/<n> --jq <filter>`: applies the filter to the issue
# JSON in FAKE_ISSUE with the real jq, or fails like an unreachable API when FAKE_ISSUE is unset.
FAKE_GH = """#!/bin/bash
[ -n "${FAKE_ISSUE:-}" ] || exit 1
while [ $# -gt 0 ]; do
    [ "$1" = --jq ] && { printf '%s' "$FAKE_ISSUE" | jq -r "$2"; exit; }
    shift
done
exit 1
"""

# Stands in for coreutils' timeout, which macOS lacks and Alice's cloud sessions have.
FAKE_TIMEOUT = """#!/bin/bash
shift
exec "$@"
"""


def issue(labels=(), assignees=("alice-bot",)):
    """The issue JSON the fake gh answers with."""
    return json.dumps({"labels": [{"name": name} for name in labels],
                       "assignees": [{"login": login} for login in assignees]})


@pytest.fixture(name="clone")
def fixture_clone(tmp_path, monkeypatch):
    """A clone of a bare remote whose master already holds a workflow, with the hook installed and
    a gh that reports issue 1 as still Alice's."""
    for name, value in GIT_IDENTITY.items():
        monkeypatch.setenv(name, value)
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    for name, script in (("gh", FAKE_GH), ("timeout", FAKE_TIMEOUT)):
        (bin_directory / name).write_text(script)
        (bin_directory / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_directory}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_ISSUE", issue())
    remote = tmp_path / "remote.git"
    clone = tmp_path / "clone"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=master", str(remote))
    git(tmp_path, "clone", "--quiet", str(remote), str(clone))
    git(clone, "checkout", "--quiet", "-b", "master")
    commit_file(clone, ".github/workflows/ci.yml", "on: push\n")
    assert git(clone, "push", "--quiet", "origin", "master").returncode == 0
    hooks = Path(git(clone, "rev-parse", "--git-path", "hooks").stdout.strip())
    shutil.copy(HOOK, clone / hooks / "pre-push")
    git(clone, "checkout", "--quiet", "-b", "alice-1-fix")
    return clone


@pytest.mark.parametrize("path", [".github/workflows/ci.yml", ".github/actions/x/action.yml",
                                  ".github/workflows/pr\u00e9.yml",
                                  '.github/workflows/a"b.yml'])
def test_new_branch_changing_workflow_or_action_files_is_refused(clone, path):
    """A first push of a branch whose commits touch workflow or action files is refused."""
    commit_file(clone, "app.py", "print(1)\n")
    commit_file(clone, path, "changed\n")

    pushed = git(clone, "push", "origin", "alice-1-fix")

    assert pushed.returncode != 0
    assert "refused" in pushed.stderr and path in pushed.stderr


def test_later_push_is_refused_only_for_its_own_workflow_commits(clone):
    """On an existing branch only the commits not yet on the remote are checked."""
    commit_file(clone, "app.py", "print(1)\n")
    assert git(clone, "push", "--quiet", "origin", "alice-1-fix").returncode == 0
    commit_file(clone, "app.py", "print(2)\n")
    assert git(clone, "push", "--quiet", "origin", "alice-1-fix").returncode == 0
    commit_file(clone, ".github/workflows/ci.yml", "on: pull_request\n")
    workflow_commit = git(clone, "rev-parse", "--short=12", "HEAD").stdout.strip()

    pushed = git(clone, "push", "origin", "alice-1-fix")

    assert pushed.returncode != 0
    blocked_lines = [line for line in pushed.stderr.splitlines() if "ci.yml" in line]
    assert blocked_lines == [f"  {workflow_commit} .github/workflows/ci.yml"]


def test_merging_master_that_changed_a_workflow_is_allowed(clone):
    """A clean merge of master's own workflow change is not the branch's change, so it passes."""
    commit_file(clone, "app.py", "print(1)\n")
    assert git(clone, "push", "--quiet", "origin", "alice-1-fix").returncode == 0
    git(clone, "checkout", "--quiet", "master")
    commit_file(clone, ".github/workflows/ci.yml", "on: [push, pull_request]\n")
    # A person's push to master; this bypasses the hook as the ruleset's bypass list does.
    assert git(clone, "push", "--quiet", "--no-verify", "origin", "master").returncode == 0
    git(clone, "checkout", "--quiet", "alice-1-fix")
    assert git(clone, "merge", "--quiet", "--no-edit", "origin/master").returncode == 0

    pushed = git(clone, "push", "origin", "alice-1-fix")

    assert pushed.returncode == 0, pushed.stderr


def test_a_push_during_an_unfinished_merge_is_refused(clone):
    """A merge stopped on a conflict leaves HEAD before the merge; pushing then would send the
    branch without master, so the push waits for the merge to be committed. A push of another
    ref, as memory.py makes, still goes through."""
    commit_file(clone, "app.py", "print(1)\n")
    assert git(clone, "push", "--quiet", "origin", "alice-1-fix").returncode == 0
    git(clone, "checkout", "--quiet", "master")
    commit_file(clone, "app.py", "print(2)\n")
    assert git(clone, "push", "--quiet", "--no-verify", "origin", "master").returncode == 0
    git(clone, "checkout", "--quiet", "alice-1-fix")
    commit_file(clone, "app.py", "print(3)\n")
    assert git(clone, "merge", "--quiet", "origin/master").returncode != 0

    pushed = git(clone, "push", "origin", "alice-1-fix")

    assert pushed.returncode != 0
    assert "merge is in progress" in pushed.stderr
    memory_push = git(clone, "push", "origin", "HEAD~1:refs/heads/alice-memory")
    assert memory_push.returncode == 0, memory_push.stderr


@pytest.mark.parametrize("stopped_issue", [
    issue(labels=("Bug", "skip-alice")),
    issue(assignees=("someone",)),
])
@pytest.mark.parametrize("refspec", ["alice-1-fix", "HEAD", "HEAD:alice-1-fix"])
def test_a_push_after_a_person_stopped_alice_on_the_issue_is_refused(
        clone, monkeypatch, stopped_issue, refspec):
    """skip-alice on the branch's issue, or alice-bot no longer assigned, refuses the push, however
    the push names the branch."""
    commit_file(clone, "app.py", "print(1)\n")
    monkeypatch.setenv("FAKE_ISSUE", stopped_issue)

    pushed = git(clone, "push", "origin", refspec)

    assert pushed.returncode != 0
    assert "a person took it over" in pushed.stderr


def test_an_unreadable_issue_lets_the_push_through(clone, monkeypatch):
    """A failed lookup warns and pushes: the checkpoints remain the rule, and a GitHub outage
    must not hold every push."""
    commit_file(clone, "app.py", "print(1)\n")
    monkeypatch.delenv("FAKE_ISSUE")

    pushed = git(clone, "push", "origin", "alice-1-fix")

    assert pushed.returncode == 0, pushed.stderr
    assert "could not read issue #1" in pushed.stderr
