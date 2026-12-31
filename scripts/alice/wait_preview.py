#!/usr/bin/env python3
"""Waits for a PR's preview deployment to finish and says what it serves.

  wait_preview.py <pr number> <commit>

Placeholder for your preview workflow: this reads the comment of one that follows the contract
below (WORKFLOW). TODO: name yours, its marker and its preview hosts.

The workflow (`.github/workflows/preview-publish.yml`) posts one comment, as
github-actions[bot], starting `<!-- preview-deployment -->`, when a deployment starts ("Preview
deployment in progress"), and edits it when it ends ("Preview deployed", "Preview deployment
failed" or "... canceled"), naming the commit it built. This reads that comment over REST every
30 seconds, as a cloud session must, and exits:

  0  the preview serves `commit`; the last line is its URL
  1  the deployment for `commit` failed or was canceled, or, with nothing watched changed since,
     the earlier deployment the preview would serve did
  2  the comment shows an earlier commit deployed, and no file the workflow watches changed between
     it and `commit`: the push deployed nothing, and the preview serves the same code
  3  no answer within about 9 minutes, under the Bash tool's 10-minute limit for one command: run it
     again; a deployment usually settles within a few calls
"""
import fnmatch
import json
import re
import subprocess
import sys
import time
from pathlib import Path

MARKER = "<!-- preview-deployment -->"
WORKFLOW_AUTHOR = "github-actions[bot]"
DEPLOYED = "Preview deployed"
FAILED = ("Preview deployment failed", "Preview deployment canceled")
# TODO: the hosts your previews are served from; any other URL in the comment is not used.
PREVIEW_URL = re.compile(r"^https://[a-z0-9-]+\.preview\.example\.com/?$")
POLL_SECONDS = 30
# A read the proxy leaves hanging is retried instead of holding the wait past its deadline.
READ_TIMEOUT_SECONDS = 60
# With a last read (60 s) and sleep (30 s), one call ends inside the Bash tool's 600 s maximum.
TIMEOUT_SECONDS = 8 * 60
REPO_ROOT = Path(__file__).resolve().parents[2]
REST = REPO_ROOT / "scripts" / "github" / "rest.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "preview-publish.yml"


def preview_status(comments):
    """The workflow's preview comment as (title, short commit, URL), or None before it exists.

    Only the workflow's own comment counts, the first one starting with the marker, as the
    workflow's upsert finds it: anyone can post a comment that quotes the marker."""
    for comment in comments:
        if comment["user"]["login"] != WORKFLOW_AUTHOR or not comment["body"].startswith(MARKER):
            continue
        lines = [line.strip() for line in comment["body"].splitlines()]
        commit = next((line.split("`")[1] for line in lines if line.startswith("- Commit:")), "")
        url = next((line.split(": ", 1)[1] for line in lines if line.startswith("- Preview:")),
                   "")
        return lines[1], commit, url
    return None


def watched_paths():
    """The path patterns that trigger a deployment on push, as the workflow lists them."""
    patterns, in_push, in_paths = [], False, False
    for line in WORKFLOW.read_text().splitlines():
        if re.match(r"^  \w", line):
            in_push, in_paths = line.strip() == "push:", False
        elif in_push and line.strip() == "paths:":
            in_paths = True
        elif in_paths and (not line.strip() or line.strip().startswith("#")):
            continue
        elif in_paths and line.strip().startswith("- "):
            patterns.append(line.strip()[2:].strip("'\""))
        elif in_paths:
            in_paths = False
    if not patterns:
        # An empty list would read every push as deploying nothing.
        raise RuntimeError(f"Found no push paths in {WORKFLOW}; update watched_paths().")
    return patterns


def deploys_nothing(earlier, commit):
    """Whether no file between `earlier` and `commit` matches a pattern the workflow watches."""
    changed = subprocess.run(["git", "diff", "--name-only", "--no-renames", earlier, commit],
                             capture_output=True, text=True, check=True).stdout.split()
    patterns = [pattern.replace("**", "*") for pattern in watched_paths()]
    return not any(fnmatch.fnmatch(path, pattern) for path in changed for pattern in patterns)


def same_code(shown, commit):
    """Whether the preview's commit builds what `commit` would; False when git cannot tell (a
    commit this clone lacks), so the wait goes on until the head's own deployment settles."""
    try:
        return deploys_nothing(shown, commit)
    except subprocess.CalledProcessError as error:
        print(f"Comparing {shown} with {commit[:7]} failed, waiting on: {error.stderr.strip()}",
              file=sys.stderr)
        return False


def read_comments(pr):
    """The PR's general comments, oldest first, through the REST helper the PR skills use."""
    output = subprocess.run([sys.executable, str(REST), "comments", str(pr)],
                            capture_output=True, text=True, check=True,
                            timeout=READ_TIMEOUT_SECONDS).stdout
    return json.loads(output)


def main():
    """Polls until the preview comment settles for the commit; see the module docstring."""
    pr, commit = sys.argv[1], sys.argv[2]
    started = time.monotonic()
    status = None
    while time.monotonic() - started <= TIMEOUT_SECONDS:
        try:
            status = preview_status(read_comments(pr))
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            # One failed read through the session's proxy is not the deployment's answer.
            print(f"Reading the PR's comments failed, retrying: {error}", file=sys.stderr)
            status = None
        if status:
            title, shown, url = status
            if title == DEPLOYED and not PREVIEW_URL.match(url):
                print(f"The preview comment names an unexpected URL, {url!r}; not using it.")
                return 1
            if shown and commit.startswith(shown):
                if title == DEPLOYED:
                    print(f"{title} for {shown}:\n{url}")
                    return 0
                if title in FAILED:
                    print(f"{title} for {shown}; see the workflow run in the PR comment.")
                    return 1
            elif shown and (title == DEPLOYED or title in FAILED) and same_code(shown, commit):
                if title in FAILED:
                    print(f"No deployment for {commit[:7]}: nothing the workflow watches changed "
                          f"since {shown}, whose deployment ended as: {title}.")
                    return 1
                print(f"No deployment for {commit[:7]}: nothing the workflow watches changed "
                      f"since {shown}, which the preview serves.\n{url}")
                return 2
        time.sleep(POLL_SECONDS)
    print(f"The preview for {commit[:7]} did not settle within {TIMEOUT_SECONDS // 60} minutes; "
          f"run again. Last status: {status}.")
    return 3


if __name__ == "__main__":
    sys.exit(main())
