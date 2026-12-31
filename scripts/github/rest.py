#!/usr/bin/env python3
"""GitHub pull-request operations for the PR skills, over REST.

Claude Code cloud sessions (CLAUDE_CODE_REMOTE=true) reach GitHub through Anthropic's proxy,
which refuses GraphQL, so `gh pr ...`, `gh issue list` and `gh api graphql` fail there while
`gh api` REST works. The proxy adds REST routes for the GraphQL-only operations: review-thread
state, thread resolution and ready-for-review (`/pulls/{n}/ccr/...`). Locally those three
operations use GraphQL; everything else is the same REST call in both places, and every command
prints the same JSON shape in both places.

The proxy also serves `/pulls/{n}/ccr/auto_merge`, which nothing here calls: `pr-merge` merges
now, pinned to the head the caller checked, and only /lgtm runs it.

Usage: python3 scripts/github/rest.py <command> [args]   (run with --help for the list)
The repository comes from GH_REPO (owner/name) or the `origin` remote.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# Run as a script or loaded by path from a test, so its sibling module is found either way.
sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from utils import GhError, clean, gh, pages, without_workflow_markers

# A line declares the link (AGENTS.md, one line per issue), after a list marker or bold;
# the same words inside a sentence, a quote or a parenthesis ("does not fix #N") do not.
LINKED_ISSUE_PATTERN = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?(?:\*\*|__)?(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?|part of)"
    r"[ \t]*:?[ \t]*#(\d+)",
    re.IGNORECASE | re.MULTILINE,
)

# The review bot of /autoreview is Bob (https://github.com/alexandrosandre/bob-review-agent): its
# check is the job of bob-review.yml and its run that workflow's name. Both are matched exactly and
# case-insensitively: a substring match would take a CI job that only mentions the bot for the
# bot. TODO: name your own review bots' checks and runs.
REVIEW_BOT_CHECKS = {"bob-review"}
REVIEW_BOT_RUNS = {"bob review"}
# Check-run statuses before `completed`, and the commit-status `pending`, as `check_run_state`
# uppercases them.
ACTIVE_CHECK_STATES = {"QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED", "PENDING"}

# wait-checks exit codes; 1 is a failed gh call and 2 a usage error.
EXIT_HEAD_MOVED = 3
EXIT_CI_TIMEOUT = 4
EXIT_REVIEW_PENDING = 6
EXIT_NO_CI = 7
EXIT_CONFLICTING = 8
POLL_INTERVAL = 30
# Consecutive failed polls wait-checks rides out before exiting 1: one 502 or proxy hang in an
# hour of polling must not end the wait.
MAX_FAILED_POLLS = 3
# GitHub's largest page.
PAGE_SIZE = 100
# Runs started by a review or comment (a workflow that answers mentions, Alice's nudge) test
# nothing on the head, and some sleep for minutes, so the wait leaves them out.
REVIEW_EVENT_TRIGGERS = {"pull_request_review", "pull_request_review_comment", "issue_comment"}
# Alice's nudge also runs on a pull_request label, which the event alone cannot tell apart.
UNRELATED_WORKFLOWS = {".github/workflows/alice-nudge.yml"}
# The preview deployment is for the people who try the change: no review step reads it, and its
# deploy job can fail for reasons outside the branch, so the wait does not end on it. The
# workflow's other jobs stay CI: on a PR labeled `preview` they may be the only CI that builds the
# images. TODO: name your preview workflow and its deploy job.
PREVIEW_WORKFLOW = ".github/workflows/preview-publish.yml"
PREVIEW_DEPLOY_JOB = "deploy"
# Runs on every PR head and only on opened/synchronize/reopened, so its run proves the PR's CI
# registered; push-triggered workflows run on any branch and a label starts other workflows.
# TODO: name a workflow of yours that runs on every pull request, with no path filter.
CI_WITNESS_WORKFLOW = ".github/workflows/pull-request-checks.yml"
CI_CAP = 60 * 60
SETTLE_CAP = 6 * 60

GRAPHQL_REVIEW_THREADS = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) {
        nodes {
          id
          isResolved
          isOutdated
          path
          line
          comments(first: 1) { nodes { databaseId } }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

GRAPHQL_RESOLVE_THREAD = """
mutation($threadId: ID!) {
  resolveReviewThread(input: {threadId: $threadId}) { thread { isResolved } }
}
"""


def is_cloud_session():
    return os.environ.get("CLAUDE_CODE_REMOTE") == "true"


def parse_repository(remote_url):
    """Return `owner/name` from a git remote URL (SSH, HTTPS, or the cloud session's proxy)."""
    path = re.sub(r"\.git$", "", remote_url.strip().rstrip("/"))
    segments = re.split(r"[/:]", path)
    return f"{segments[-2]}/{segments[-1]}"


def repository():
    if os.environ.get("GH_REPO"):
        return os.environ["GH_REPO"]
    remote = subprocess.run(
        ["git", "remote", "get-url", "origin"], capture_output=True, text=True, check=True
    )
    return parse_repository(remote.stdout)


def current_branch():
    return subprocess.run(
        ["git", "branch", "--show-current"], capture_output=True, text=True, check=True
    ).stdout.strip()


def api(path, method="GET", payload=None):
    arguments = ["api", "-X", method, path]
    if payload is not None:
        arguments += ["--input", "-"]
    output = gh(arguments, payload)
    return json.loads(output) if output.strip() else None


def api_list(path, items=".[]"):
    """Every item of a paginated REST list; `items` is the jq path to the page's items.

    Pages are requested by number until a short one: `gh api --paginate` follows the `Link`
    header to `repositories/{id}/...` URLs, which the cloud session's proxy refuses."""
    separator = "&" if "?" in path else "?"
    result = []
    page = 1
    while True:
        output = gh(["api", f"{path}{separator}per_page={PAGE_SIZE}&page={page}", "--jq", items])
        batch = [json.loads(line) for line in output.splitlines() if line.strip()]
        result += batch
        if len(batch) < PAGE_SIZE:
            return result
        page += 1


# Shape normalization: pure functions.


def pull_state(pull):
    if pull.get("merged") or pull.get("merged_at"):
        return "MERGED"
    return pull["state"].upper()


def mergeable_state(mergeable):
    """REST `mergeable` is null while GitHub computes it; gh reports that as UNKNOWN."""
    if mergeable is None:
        return "UNKNOWN"
    return "MERGEABLE" if mergeable else "CONFLICTING"


def linked_issue_numbers(body):
    numbers = []
    for match in LINKED_ISSUE_PATTERN.finditer(body or ""):
        number = int(match.group(1))
        if number not in numbers:
            numbers.append(number)
    return numbers


def normalize_pull(pull, linked_issues):
    """A REST pull request in the field names of `gh pr view --json`."""
    return {
        "number": pull["number"],
        "url": pull["html_url"],
        "title": pull["title"],
        "body": pull["body"] or "",
        "state": pull_state(pull),
        "isDraft": pull["draft"],
        "mergeable": mergeable_state(pull.get("mergeable")),
        "headRefName": pull["head"]["ref"],
        "headRefOid": pull["head"]["sha"],
        "baseRefName": pull["base"]["ref"],
        "author": {"login": pull["user"]["login"]},
        "linkedIssues": linked_issues,
    }


def check_run_state(check_run):
    """The `state` `gh pr checks` shows: the conclusion once completed, else the status."""
    if check_run["status"] == "completed":
        return check_run["conclusion"].upper()
    return check_run["status"].upper()


def normalize_checks(check_runs, statuses):
    checks = [
        {
            "name": run["name"],
            "state": check_run_state(run),
            "link": run["details_url"],
            "checkSuiteId": run["check_suite"]["id"],
        }
        for run in check_runs
    ]
    checks += [
        {
            "name": status["context"],
            "state": status["state"].upper(),
            "link": status["target_url"],
            "checkSuiteId": None,
        }
        for status in statuses
    ]
    return sorted(checks, key=lambda check: check["name"].lower())


def normalize_run(run):
    """A REST workflow run in the field names of `gh run list --json`, plus `path` and
    `checkSuiteId`, which wait-checks reads and gh does not have."""
    return {
        "databaseId": run["id"],
        "name": run["name"],
        "status": run["status"],
        "conclusion": run["conclusion"] or "",
        "url": run["html_url"],
        "headSha": run["head_sha"],
        "event": run["event"],
        "path": run["path"],
        "checkSuiteId": run["check_suite_id"],
    }


def review_role(name, review_names, preview=False):
    if preview:
        return "preview"
    return "review" if name.lower() in review_names else "ci"


def wait_entries(checks, runs):
    """Every check and run of a head, with its role and whether it is still active; `checks` and
    `runs` are the normalized shapes of the `checks` and `runs` commands. Runs a review or
    comment started, and Alice's nudge, test nothing on the head and are left out with their
    jobs' checks, which share the run's check suite; the preview workflow's deploy job's check,
    found the same way, gets the role `preview`, and so does its run once that check exists:
    until then its image builds may still be about to register."""
    skipped_suites = {
        run["checkSuiteId"] for run in runs
        if run["event"] in REVIEW_EVENT_TRIGGERS
        or run["path"] in UNRELATED_WORKFLOWS
    }
    preview_suites = {run["checkSuiteId"] for run in runs if run["path"] == PREVIEW_WORKFLOW}
    deploying_suites = {
        check["checkSuiteId"] for check in checks
        if check["checkSuiteId"] in preview_suites and check["name"] == PREVIEW_DEPLOY_JOB
    }
    entries = [
        {
            "kind": "check",
            "name": check["name"],
            "state": check["state"],
            "role": review_role(
                check["name"], REVIEW_BOT_CHECKS,
                check["checkSuiteId"] in deploying_suites and check["name"] == PREVIEW_DEPLOY_JOB,
            ),
            "active": check["state"] in ACTIVE_CHECK_STATES,
            "witness": False,
            "link": check["link"],
        }
        for check in checks
        if check["checkSuiteId"] not in skipped_suites
    ]
    entries += [
        {
            "kind": f"run {run['databaseId']}",
            "name": run["name"],
            "state": (run["conclusion"] or run["status"]).upper(),
            "role": review_role(
                run["name"], REVIEW_BOT_RUNS, run["checkSuiteId"] in deploying_suites
            ),
            "active": run["status"] != "completed",
            "witness": run["path"] == CI_WITNESS_WORKFLOW,
            "link": run["url"],
        }
        for run in runs
        if run["checkSuiteId"] not in skipped_suites
    ]
    return entries


class CheckWait:  # pylint: disable=too-few-public-methods
    """The caps of /autoreview's wait, fed one snapshot of a head's entries at a time.

    Non-review checks and runs get `ci_cap` seconds from the first snapshot. Once none is
    active, the review bot gets `settle_cap` seconds; a non-review one that turns active again (a
    re-run) restarts that settle. The preview deployment does not hold the wait by itself, but
    while it runs the settle does not start, until `ci_cap` has passed: a review bot outlasts
    the settle after the other CI jobs now and then, and waiting for it then costs nothing the
    deployment is not already taking. GitHub registers a head's runs a few
    seconds after a push or a ready-for-review, so `done` needs two snapshots in a row with the
    CI_WITNESS_WORKFLOW run and nothing active. A head without that run when the settle ends is
    `no-ci`: its PR checks never registered.
    """

    def __init__(self, ci_cap, settle_cap):
        self.ci_cap = ci_cap
        self.settle_cap = settle_cap
        self.started_at = None
        self.settle_started_at = None
        self.previous_quiet = False

    def observe(self, entries, now):
        """None while waiting, else the outcome: `done`, `ci-timeout`, `no-ci` or
        `review-pending`."""
        if self.started_at is None:
            self.started_at = now
        if any(entry["active"] and entry["role"] == "ci" for entry in entries):
            self.settle_started_at = None
            self.previous_quiet = False
            return "ci-timeout" if now - self.started_at >= self.ci_cap else None
        active_roles = {entry["role"] for entry in entries if entry["active"]}
        deploying = "preview" in active_roles
        active_roles.discard("preview")
        has_ci = any(entry["witness"] for entry in entries)
        quiet = has_ci and not active_roles
        if quiet and self.previous_quiet:
            return "done"
        self.previous_quiet = quiet
        if deploying and now - self.started_at < self.ci_cap:
            self.settle_started_at = None
            return None
        if self.settle_started_at is None:
            self.settle_started_at = now
        if now - self.settle_started_at < self.settle_cap:
            return None
        if not has_ci:
            return "no-ci"
        return "review-pending" if active_roles else None


def normalize_comment(comment):
    return {
        "databaseId": comment["id"],
        "author": {"login": comment["user"]["login"]},
        "authorType": comment["user"]["type"],
        "reviewId": comment["pull_request_review_id"],
        "body": comment["body"],
        "createdAt": comment["created_at"],
        "updatedAt": comment["updated_at"],
        "url": comment["html_url"],
    }


def threads_from_ccr(ccr_threads, review_comments):
    """Thread state from the proxy's `ccr/review_threads` route.

    Observed shape: a JSON array of `{"resolved", "outdated", "path", "line", "comment_ids"}`.
    The root comment is the listed comment that replies to nothing; `comment_ids` order was not
    observed with replies.
    """
    in_reply_to = {comment["id"]: comment.get("in_reply_to_id") for comment in review_comments}
    threads = []
    for thread in ccr_threads:
        roots = [cid for cid in thread["comment_ids"] if not in_reply_to.get(cid)]
        threads.append(
            {
                "rootCommentId": min(roots or thread["comment_ids"]),
                "isResolved": thread["resolved"],
                "isOutdated": thread["outdated"],
                "path": thread["path"],
                "line": thread["line"],
            }
        )
    return threads


def threads_from_graphql(nodes):
    return [
        {
            "rootCommentId": node["comments"]["nodes"][0]["databaseId"],
            "isResolved": node["isResolved"],
            "isOutdated": node["isOutdated"],
            "path": node["path"],
            "line": node["line"],
        }
        for node in nodes
    ]


def attach_comments(threads, review_comments):
    """Each thread with its root comment and replies, oldest first, from the REST comments."""
    by_root = {}
    for comment in sorted(review_comments, key=lambda comment: comment["id"]):
        root = comment.get("in_reply_to_id") or comment["id"]
        by_root.setdefault(root, []).append(normalize_comment(comment))
    return [{**thread, "comments": by_root.get(thread["rootCommentId"], [])} for thread in threads]


def trim_issue_comment(comment):
    return {
        "id": comment["id"],
        "user": {"login": comment["user"]["login"], "type": comment["user"]["type"]},
        "body": comment["body"],
        "created_at": comment["created_at"],
        "updated_at": comment["updated_at"],
        "html_url": comment["html_url"],
    }


def trim_review(review):
    return {
        "id": review["id"],
        "user": {"login": review["user"]["login"], "type": review["user"]["type"]},
        "state": review["state"],
        "body": review["body"],
        "submitted_at": review.get("submitted_at"),
        "commit_id": review["commit_id"],
        "html_url": review["html_url"],
    }


# Commands.


def open_pull_number(repo, branch):
    owner = repo.split("/")[0]
    pulls = api_list(f"repos/{repo}/pulls?state=open&head={owner}:{branch}")
    return pulls[0]["number"] if pulls else None


def resolve_number(repo, number):
    if number:
        return number
    branch = current_branch()
    found = open_pull_number(repo, branch)
    if not found:
        sys.exit(f"No open pull request for branch {branch}.")
    return found


def head_checks(repo, sha):
    return normalize_checks(
        api_list(f"repos/{repo}/commits/{sha}/check-runs", ".check_runs[]"),
        api(f"repos/{repo}/commits/{sha}/status")["statuses"],
    )


def head_runs(repo, sha):
    runs = api_list(f"repos/{repo}/actions/runs?head_sha={sha}", ".workflow_runs[]")
    return [normalize_run(run) for run in runs]


WAIT_OUTCOMES = {
    "done": (
        0,
        "every check and run but a preview deployment is finished; the last line names the ones"
        " that failed",
    ),
    "ci-timeout": (EXIT_CI_TIMEOUT, "a non-review check or run is still active at the CI cap"),
    "review-pending": (EXIT_REVIEW_PENDING, "the review bot is still active at the settle cap"),
    "no-ci": (EXIT_NO_CI, "the PR's CI did not register for this head by the settle cap"),
    "conflicting": (
        EXIT_CONFLICTING, "the PR conflicts with its base, so its pull_request CI cannot start"
    ),
}


# Finished states that need no triage; any other finished state is a failure to read.
PASSED_STATES = {"SUCCESS", "SKIPPED", "NEUTRAL"}


def failure_line(entries):
    """The last line of a finished wait, naming each entry that did not pass: the exit code is 0
    whether or not one failed, and a reader of the output's tail (`| tail`) sees this line."""
    failed = [f"{entry['name']} ({entry['state']})" for entry in entries
              if not entry["active"] and entry["state"] not in PASSED_STATES]
    return f"failed: {len(failed)}: {', '.join(failed)}" if failed else "failed: none"


def wait_for_checks(repo, number, head):
    """Poll the PR head until CheckWait decides, then print one line per entry and exit with the
    outcome's code. A head other than `head` (a prefix is enough), or a PR no longer open, exits
    at once; each poll reads the PR after the entries, so a push during the reads is seen."""
    wait = CheckWait(CI_CAP, SETTLE_CAP)
    failed_polls = 0
    full_head = None
    while True:
        try:
            if full_head is None:
                current = api(f"repos/{repo}/pulls/{number}")["head"]["sha"]
                full_head = current if current.startswith(head or "") else head
            entries = wait_entries(head_checks(repo, full_head), head_runs(repo, full_head))
            pull = api(f"repos/{repo}/pulls/{number}")
        except GhError as error:
            failed_polls += 1
            if failed_polls >= MAX_FAILED_POLLS:
                raise
            print(f"{time.strftime('%H:%M:%S')} poll failed, retrying: {error}", flush=True)
            time.sleep(POLL_INTERVAL)
            continue
        failed_polls = 0
        sha = pull["head"]["sha"]
        if pull_state(pull) != "OPEN" or sha != full_head:
            print(f"#{number} is {pull_state(pull)} at {sha[:8]}; waited for {full_head[:8]}")
            sys.exit(EXIT_HEAD_MOVED)
        conflicting = mergeable_state(pull["mergeable"]) == "CONFLICTING"
        if conflicting and not any(entry["witness"] for entry in entries):
            outcome = "conflicting"
        else:
            outcome = wait.observe(entries, time.monotonic())
        if outcome:
            code, summary = WAIT_OUTCOMES[outcome]
            print(f"#{number} {sha[:8]}: {outcome}: {summary}")
            for entry in entries:
                marker = "ACTIVE" if entry["active"] else ""
                print(f"{marker:<7} {entry['state']:<16} {entry['role']:<16} {entry['kind']:<16} "
                      f"{entry['name']}  {entry['link']}")
            # Agents read the tail, so the last line says how the wait ended: the failures when
            # everything finished, else the outcome, since "failed: none" would read as green.
            print(failure_line(entries) if outcome == "done" else f"{outcome}: {summary}")
            sys.exit(code)
        active = [entry["name"] for entry in entries if entry["active"]]
        print(f"{time.strftime('%H:%M:%S')} waiting on {len(active)}: {', '.join(active)}",
              flush=True)
        time.sleep(POLL_INTERVAL)


def view_pull(repo, number):
    pull = api(f"repos/{repo}/pulls/{number}")
    linked = [
        {"number": issue, "title": api(f"repos/{repo}/issues/{issue}")["title"]}
        for issue in linked_issue_numbers(pull["body"])
    ]
    return normalize_pull(pull, linked)


def visible_bodies(items, kind, removed):
    """Each item with its body as a person sees it on GitHub, the hidden text left out and named
    in `removed` (utils.py)."""
    result = []
    for item in items:
        author = item["user"]["login"]
        when = item.get("created_at") or item.get("submitted_at")
        body = clean(without_workflow_markers(author, item["body"]), item["body_html"],
                     f"{kind} {item['id']} by {author} on {when}", removed)
        result.append(item | {"body": body})
    return result


def bodies(path, kind, removed):
    """A list of comments or reviews; with `removed`, a list, as visible_bodies gives them."""
    items = api_list(path) if removed is None else pages(path)
    return items if removed is None else visible_bodies(items, kind, removed)


def review_threads(repo, number, removed=None):
    path = f"repos/{repo}/pulls/{number}/comments"
    listed = api_list(path) if removed is None else pages(path)
    review_comments = (
        listed if removed is None else visible_bodies(listed, "review comment", removed)
    )
    if is_cloud_session():
        threads = threads_from_ccr(
            # The proxy answers every thread in one response and ignores page parameters.
            api(f"repos/{repo}/pulls/{number}/ccr/review_threads"), listed
        )
    else:
        threads = threads_from_graphql(graphql_thread_nodes(repo, number))
    return attach_comments(threads, review_comments)


def graphql_thread_nodes(repo, number):
    owner, name = repo.split("/")
    output = gh(
        [
            "api", "graphql", "--paginate",
            "-f", f"query={GRAPHQL_REVIEW_THREADS}",
            "-F", f"owner={owner}", "-F", f"name={name}", "-F", f"number={number}",
            "--jq", ".data.repository.pullRequest.reviewThreads.nodes[]",
        ]
    )
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def resolve_thread(repo, number, root_comment_id):
    if is_cloud_session():
        api(f"repos/{repo}/pulls/{number}/ccr/comments/{root_comment_id}/resolve", "POST")
        return
    # Thread node IDs are looked up at resolve time, never cached (they change as threads move).
    for node in graphql_thread_nodes(repo, number):
        if node["comments"]["nodes"][0]["databaseId"] == root_comment_id:
            gh(["api", "graphql", "-f", f"query={GRAPHQL_RESOLVE_THREAD}",
                "-f", f"threadId={node['id']}"])
            return
    sys.exit(f"No review thread starts with comment {root_comment_id} on #{number}.")


def mark_ready(repo, number):
    if is_cloud_session():
        api(f"repos/{repo}/pulls/{number}/ccr/ready_for_review", "POST")
    else:
        gh(["pr", "ready", str(number), "--repo", repo])


def read_file(path):
    with open(path, encoding="utf-8") as file:
        return file.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    commands = parser.add_subparsers(dest="command", required=True)

    find = commands.add_parser(
        "pr-for-branch", help="print the open PR's number for a branch, or nothing"
    )
    find.add_argument("branch", nargs="?")

    view = commands.add_parser("pr-view", help="PR fields as `gh pr view --json` names them")
    view.add_argument("number", nargs="?", type=int, help="default: the current branch's open PR")

    create = commands.add_parser(
        "pr-create", help="open a draft PR for the current (pushed) branch; prints its URL"
    )
    create.add_argument("--title-file", required=True)
    create.add_argument("--body-file", required=True)
    create.add_argument("--base", default="master")

    edit = commands.add_parser(
        "pr-edit", help="replace a PR's body, and its title when given; prints its URL"
    )
    edit.add_argument("number", type=int)
    edit.add_argument("--title-file")
    edit.add_argument("--body-file", required=True)

    for name, help_text in [
        ("pr-ready", "mark a draft PR ready for review"),
        ("checks", "check runs and commit statuses on the PR head, as `gh pr checks` states"),
        ("runs", "workflow runs on the PR head, as `gh run list --json` names them"),
        ("threads", "review threads with resolved/outdated state and their comments"),
        ("comments", "general (issue) comments on the PR"),
        ("reviews", "review summaries on the PR"),
    ]:
        command = commands.add_parser(name, help=help_text)
        command.add_argument("number", nargs="?", type=int)
        if name in ("threads", "comments", "reviews"):
            command.add_argument(
                "--visible", action="store_true",
                help="bodies as GitHub shows them, in Markdown's shape, without HTML comments "
                     "or invisible characters; what was left out is counted on stderr, unquoted")

    wait_help = (
        "wait until a PR head's checks, runs and review bot finish, polling every 30 seconds; "
        f"exit 0 when they do, {EXIT_HEAD_MOVED} when the head moved or the PR closed, "
        f"{EXIT_CI_TIMEOUT} when non-review checks are still active after 60 minutes, "
        f"{EXIT_REVIEW_PENDING} when the review bot is still active 6 minutes after them, "
        f"{EXIT_NO_CI} when no CI registered, "
        f"{EXIT_CONFLICTING} when it did not because the PR conflicts with its base"
    )
    wait = commands.add_parser("wait-checks", help=wait_help, description=wait_help)
    wait.add_argument("number", nargs="?", type=int)
    wait.add_argument("--head", help="the head SHA to wait for (default: the PR's head now)")

    resolve = commands.add_parser("resolve-thread", help="resolve the thread a comment starts")
    resolve.add_argument("number", type=int)
    resolve.add_argument("root_comment_id", type=int)

    reviewers = commands.add_parser("request-reviewers", help="request review from people")
    reviewers.add_argument("number", type=int)
    reviewers.add_argument("logins", nargs="+")

    merge = commands.add_parser(
        "pr-merge", help="squash-merge a PR only while its head is the given commit"
    )
    merge.add_argument("number", type=int)
    merge.add_argument("head_sha")

    args = parser.parse_args()
    repo = repository()
    result = None

    if args.command == "pr-for-branch":
        number = open_pull_number(repo, args.branch or current_branch())
        print(number or "")
        return
    if args.command == "pr-create":
        pull = api(
            f"repos/{repo}/pulls",
            "POST",
            {
                "title": read_file(args.title_file).strip(),
                "body": read_file(args.body_file),
                "head": current_branch(),
                "base": args.base,
                "draft": True,
            },
        )
        print(pull["html_url"])
        return
    if args.command == "pr-edit":
        fields = {"body": read_file(args.body_file)}
        if args.title_file:
            fields["title"] = read_file(args.title_file).strip()
        pull = api(f"repos/{repo}/pulls/{args.number}", "PATCH", fields)
        print(pull["html_url"])
        return
    if args.command == "resolve-thread":
        resolve_thread(repo, args.number, args.root_comment_id)
        return
    if args.command == "request-reviewers":
        api(f"repos/{repo}/pulls/{args.number}/requested_reviewers", "POST",
            {"reviewers": args.logins})
        return
    if args.command == "pr-merge":
        # GitHub refuses the merge when the head moved past head_sha, as `--match-head-commit` does.
        result = api(f"repos/{repo}/pulls/{args.number}/merge", "PUT",
                     {"merge_method": "squash", "sha": args.head_sha})
        print(result["sha"])
        return

    number = resolve_number(repo, args.number)
    # Filled with what --visible leaves out; None reads the raw bodies.
    removed = [] if getattr(args, "visible", False) else None
    if args.command == "pr-view":
        result = view_pull(repo, number)
    elif args.command == "pr-ready":
        mark_ready(repo, number)
        return
    elif args.command == "checks":
        result = head_checks(repo, api(f"repos/{repo}/pulls/{number}")["head"]["sha"])
    elif args.command == "runs":
        result = head_runs(repo, api(f"repos/{repo}/pulls/{number}")["head"]["sha"])
    elif args.command == "wait-checks":
        wait_for_checks(repo, number, args.head)
    elif args.command == "threads":
        result = review_threads(repo, number, removed)
    elif args.command == "comments":
        comments = bodies(f"repos/{repo}/issues/{number}/comments", "comment", removed)
        result = [trim_issue_comment(comment) for comment in comments]
    elif args.command == "reviews":
        reviews = bodies(f"repos/{repo}/pulls/{number}/reviews", "review", removed)
        result = [trim_review(review) for review in reviews]
    print(json.dumps(result, indent=2))
    if removed:
        print("Removed, as GitHub does not show it: " + "; ".join(removed) + ".", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except GhError as gh_error:
        sys.exit(str(gh_error))
