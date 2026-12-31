#!/usr/bin/env python3
"""The sweep's record of the rounds it started on an issue or pull request (D38): one line per
round in an HTML comment at the end of the item's description, which GitHub does not show. An
issue's record also holds what Judy found for its pull requests while she posts no notice
(judy.py): a `judy` line each, which starts no round.

A description edit notifies nobody, where a comment notified everyone watching the item on every
round. The sweep reads the record from the item's edit history, in the newest revision the sweep
(the workflow bot) wrote that holds one, so neither a person's edit nor Alice rewriting her PR
description can fake, move or drop a round. Readers without GraphQL (Alice's cloud sessions,
where CLAUDE_CODE_REMOTE is true, and the outcome ledger) read the current description instead.

    rounds.py <issue or pull request number>    # the item's trusted record

Reads the edit history as the sweep does, or, in a cloud session, whose proxy refuses GraphQL, the
current description, which Alice's own rounds rewrite on her PRs without the record.

Prints one line per round, oldest first: when it started (UTC), its kind (`round`, `merge`,
`conflict <PR head> <master head>`, `validate <merged PR>` or `answer`) and the session it
went into, or `unconfirmed` when the start got no answer and the session is unknown, followed by
`account <n>` when the record names the account the session runs on; and one
line per finding of Judy's: when, `judy notice` or `judy would-merge`, the pull request and
its commit. The repository comes from GH_REPO (owner/name), else example-org/monorepo.
"""
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

RECORD_START = "<!-- alice-sweep rounds (the sweep reads these lines: keep them as they are)"
RECORD_END = "-->"
# A round's session, as a start answer or send names it.
SESSION_URL = re.compile(r"https://claude\.ai/code/[A-Za-z0-9_-]+")
LINE = re.compile(
    r"(?P<at>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)"
    r" (?:(?:round|merge|conflict (?P<head>[0-9a-f]+) (?P<base>[0-9a-f]+)"
    r"|validate (?P<validates>\d+)|(?P<answer>answer))"
    rf" (?P<session>{SESSION_URL.pattern}|unconfirmed)(?: account (?P<account>[1-9][0-9]*))?"
    r"|judy (?P<finding>notice|would-merge) (?P<pull_request>\d+) (?P<commit>[0-9a-f]{40,64}))")
# The record, wherever a person's edit left it. Its lines must all match LINE, which leaves no
# room for free text, so an agent reading the description may skip it as hidden text that holds
# no instructions (issue_text.py). A block holds no second start line, so an earlier start a
# person left unclosed cannot swallow the record the sweep appends after it.
RECORD = re.compile(
    rf"^{re.escape(RECORD_START)}\n"
    rf"((?:(?!{re.escape(RECORD_START)}\n)[^\n]*\n)*?){re.escape(RECORD_END)}\n?", re.MULTILINE)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# The workflow bot as GraphQL names an edit's editor.
SWEEP_EDITOR = "github-actions"
EDITS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $repo) {
    issueOrPullRequest(number: $number) {
      ... on Issue { userContentEdits(first: 20, after: $after) { ...edits } }
      ... on PullRequest { userContentEdits(first: 20, after: $after) { ...edits } }
    }
  }
}
fragment edits on UserContentEditConnection {
  pageInfo { hasNextPage endCursor }
  nodes { diff editor { __typename login } }
}
"""


@dataclass(frozen=True)
class Round:
    """One round the sweep started, or may have started."""

    at: datetime
    # The session it went into; None when the start got no answer.
    session: str | None
    merge: bool = False
    # The PR head and master head a conflict round was sent for (D46).
    conflict: tuple[str, str] | None = None
    # The merged PR a validation round checks (D47).
    validates: int | None = None
    # A round that answers a person's request on a closed issue (D43).
    answer: bool = False
    # The account whose routine started the session or that delivered the round into it; None
    # when unknown, as for a start that got no answer.
    account: int | None = None

    def line(self) -> str:
        if self.merge:
            kind = "merge"
        elif self.conflict:
            kind = f"conflict {self.conflict[0]} {self.conflict[1]}"
        elif self.validates is not None:
            kind = f"validate {self.validates}"
        elif self.answer:
            kind = "answer"
        else:
            kind = "round"
        line = f"{self.at.strftime(TIME_FORMAT)} {kind} {self.session or 'unconfirmed'}"
        return f"{line} account {self.account}" if self.account else line


@dataclass(frozen=True)
class Finding:
    """What Judy found for one commit of one of the issue's pull requests, written here while
    she posts no notice on it (shadow mode, or a level above the limit), so that no reviewer
    sees it: `notice` when the commit first met every rule, and `would-merge` when it still did
    once the hold after that was over."""

    at: datetime
    kind: str
    pull_request: int
    commit: str

    def line(self) -> str:
        return f"{self.at.strftime(TIME_FORMAT)} judy {self.kind} {self.pull_request} {self.commit}"


def parse_line(line: str) -> Round | Finding:
    found = LINE.fullmatch(line)
    if not found:
        raise ValueError(f"not a round record line: {line!r}")
    at = datetime.strptime(found["at"], TIME_FORMAT).replace(tzinfo=timezone.utc)
    if found["finding"]:
        return Finding(at, found["finding"], int(found["pull_request"]), found["commit"])
    return Round(
        at=at,
        session=None if found["session"] == "unconfirmed" else found["session"],
        merge=line.split()[1] == "merge",
        conflict=(found["head"], found["base"]) if found["head"] else None,
        validates=int(found["validates"]) if found["validates"] else None,
        answer=found["answer"] is not None,
        account=int(found["account"]) if found["account"] else None,
    )


def find_record(body: str) -> tuple[re.Match, list[Round | Finding]] | None:
    """The last record in `body` (newlines as \\n) and its lines, oldest first; None when it
    holds none, or one with a line that is neither a round's nor a finding's."""
    found = None
    for match in RECORD.finditer(body):
        found = match
    if not found:
        return None
    try:
        return found, [parse_line(line) for line in found[1].splitlines()]
    except ValueError:
        # A line of other text, or an impossible time such as 2026-02-30: an ordinary comment.
        return None


def record_in(body: str | None) -> list[Round | Finding] | None:
    """The rounds and findings the description's record lists, oldest first; None when it
    holds no record."""
    # GitHub's editor saves a description with \r\n line ends.
    found = find_record((body or "").replace("\r\n", "\n").replace("\r", "\n"))
    return found[1] if found else None


def without_record(body: str | None) -> str:
    """The description without its record, as a person sees it on GitHub."""
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    found = find_record(body)
    if not found:
        return body
    before, after = body[:found[0].start()].rstrip(), body[found[0].end():].strip("\n")
    return f"{before}\n\n{after}" if after else before


def with_record(body: str | None, rounds: list[Round | Finding]) -> str:
    """The description with `rounds` as its record, at its end, in place of any it held."""
    lines = "".join(f"{round_.line()}\n" for round_ in rounds)
    # A line the readers would refuse would hide every round the record holds.
    for line in lines.splitlines():
        parse_line(line)
    return f"{without_record(body)}\n\n{RECORD_START}\n{lines}{RECORD_END}\n"


def sweep_record(edit: dict) -> list[Round | Finding] | None:
    """The record in a revision the sweep wrote; None for anyone else's, or one without."""
    editor = edit["editor"]
    # GitHub sends no editor once the account was deleted.
    if not editor or editor["__typename"] != "Bot" or editor["login"] != SWEEP_EDITOR:
        return None
    return record_in(edit["diff"])


def history_record(page: Callable[[str | None], dict]) -> list[Round | Finding]:
    """The item's trusted record: the one in the newest revision the sweep wrote that holds one,
    reading the item's edit history a page at a time, newest first; empty when none does. A
    person's revision never counts: writing back a description read earlier would roll back the
    rounds recorded since. `page(after)` returns the item's userContentEdits connection
    (EDITS_QUERY) after the cursor `after`, from the start for None."""
    after = None
    while True:
        connection = page(after)
        for edit in connection["nodes"]:
            rounds = sweep_record(edit)
            if rounds is not None:
                return rounds
        if not connection["pageInfo"]["hasNextPage"]:
            return []
        after = connection["pageInfo"]["endCursor"]


def edits_page(api: Callable[..., dict], repository: str,
               number: int) -> Callable[[str | None], dict]:
    """history_record's page reader for the item, over `api` (`gh api` arguments to JSON)."""
    owner, repo = repository.split("/")

    def page(after: str | None) -> dict:
        cursor = ["-f", f"after={after}"] if after else []
        return api("graphql", "-f", f"query={EDITS_QUERY}", "-f", f"owner={owner}",
                   "-f", f"repo={repo}", "-F", f"number={number}", *cursor,
                   )["data"]["repository"]["issueOrPullRequest"]["userContentEdits"]
    return page


def gh_api(*args: str) -> dict:
    result = subprocess.run(["gh", "api", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.exit(f"gh api {args[0]} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def main(api: Callable[..., dict] = gh_api):
    if len(sys.argv) != 2 or not sys.argv[1].isdecimal():
        sys.exit(__doc__)
    repository = os.environ.get("GH_REPO", "example-org/monorepo")
    number = int(sys.argv[1])
    # The cloud sessions' proxy refuses GraphQL (scripts/github/rest.py).
    if os.environ.get("CLAUDE_CODE_REMOTE") == "true":
        print("A cloud session cannot read the edit history: this is the record in the current"
              " description, which Alice's own rounds may have rewritten.", file=sys.stderr)
        rounds = record_in(api(f"repos/{repository}/issues/{number}")["body"]) or []
    else:
        rounds = history_record(edits_page(api, repository, number))
    for round_ in rounds:
        print(round_.line())


if __name__ == "__main__":
    main()
