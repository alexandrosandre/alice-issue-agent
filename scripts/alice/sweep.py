#!/usr/bin/env python3
# pylint: disable=too-many-lines
"""Start Alice's sessions on the issues and pull requests that are hers to work.

Runs from .github/workflows/alice-sweep.yml, every 10 minutes, a quiet period after each
request and when one of her sessions ends a round (alice-nudge.yml), and applies the "Selection
and dispatch" rules of docs/design.md: an issue is picked when it is
assigned to alice-bot, quiet for 2 minutes, free of other people's branches and of their pull
requests that address it, and not held back by a label; alice-bot's own pull requests get a
review-comment round once a person's review is the latest word on them (D31), and a merge round
once the latest word is an approval or LGTM from the person reviewing the issue's work (D35), and
a conflict round when it conflicts with master and no other round is due (D46). A person's
@alice-bot on a closed issue she worked gets an answer round, which leaves it closed (D43). A
merged PR of hers at Risk 4 of 4, or one at a lower level whose Risk section asks for it, gets a
validation round once production has run it as long as that section asks, counted from the first
production deploy that ships it, unless the section rules the check out (D47).
Only a person's label changes, assignments and @mentions count (D22, D43). A round goes into the
issue's existing session when one is reachable, and starts a new session otherwise or when a
person asked to start over (D38).

--dry-run prints every decision and writes nothing; it is the mode for tests and people.
"""
import argparse
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from ledger import (SELF_MERGE_LABEL, SWEEP_ACTOR, WORKING_LABEL, declared_level, linked_issues)
# pylint: disable-next=wrong-import-position
from interrupted import INTERRUPTED_LABEL
# pylint: disable-next=wrong-import-position
from rounds import SESSION_URL, Finding, Round, edits_page, history_record, with_record
# pylint: disable-next=wrong-import-position
from risk_level import (DEFAULT_VALIDATE_AFTER_DAYS, MAX_VALIDATE_AFTER_DAYS, NO_CHECK_LINE,
                        VALIDATE_AFTER_LINE, extract_section)
# pylint: disable-next=wrong-import-position
import judy

AGENT_LOGIN = "alice-bot"
# The fixed step after the triage workflow's agent assigns alice-bot with the workflow's
# GITHUB_TOKEN, which acts as this login. Its assignments are the only bot changes that count (D22).
TRIAGE_ASSIGNMENT_ACTOR = "github-actions[bot]"

SKIP_LABEL = "skip-alice"
DONE_LABEL = "alice-done"
# On a merged PR whose validation round the sweep started: it is not read again (D47).
VALIDATED_LABEL = "alice-validated"
STALLED_LABEL = "alice-stalled"
CONTINUE_LABEL = "alice-continue"
RESTART_LABEL = "alice-restart"
# The developer who reviews an issue no developer filed or gave Alice, by its area label (D24).
# TODO: your area labels and their owners' GitHub logins.
AREA_OWNERS = {
    "Frontend": "dev-one", "Backend": "dev-two", "DevOps": "dev-two",
}
# A person's requests to run Alice again: continue from where she stopped, or start over (D36).
REQUEST_LABELS = {CONTINUE_LABEL, RESTART_LABEL}
# Alice's and the sweep's progress labels; a person's request, not their removal, lifts them.
STATUS_LABELS = {DONE_LABEL, STALLED_LABEL}
# Labels whose history the sweep reads, not only their presence (D22).
GATED_LABELS = {SKIP_LABEL, judy.HOLD_LABEL} | STATUS_LABELS | REQUEST_LABELS
# Changes that let Alice run. They count only when a person makes them, so a prompt-injected
# session acting as alice-bot can neither resume itself nor lift skip-alice.
PERMISSIVE_LABEL_CHANGES = {
    ("labeled", CONTINUE_LABEL),
    ("labeled", RESTART_LABEL),
    ("unlabeled", SKIP_LABEL),
    ("unlabeled", judy.HOLD_LABEL),
}
# Removed when a session starts, so neither a stale request nor a leftover label survives it.
CLAIM_REMOVES = (CONTINUE_LABEL, RESTART_LABEL, DONE_LABEL, STALLED_LABEL, INTERRUPTED_LABEL)

PRIORITY_LABELS = ("P0", "P1", "P2")
# Long enough for a person to finish what they are writing; event-triggered sweeps (alice-nudge.yml)
# run this long after a request, so with START_LEAD it is also how soon she starts.
QUIET_PERIOD = timedelta(minutes=2)
# How much of the quiet period a review-comment round on her pull request spends between the
# sweep's read and her session's own read of the pull request, which is where a person's later
# comment or review is taken in: the round's message carries none of their text. The claim, the
# message and her session's start take about a minute or more in most rounds, so the sweep picks
# such a round this much before the quiet period ends. The rest keeps the whole period, since the
# sweep's read fixes what her session does not read again: a merge round, where a review that
# follows the approval would find her "no go" comment as its answer and get no round; an issue's
# start, whose reviewers are named from labels triage may still be adding; and a mention sent
# into a running session, which is sent once, so an edit after it would not reach her.
START_LEAD = timedelta(minutes=1)
# Only a person's @alice-bot from this long ago at most starts an answer round on a closed issue
# of hers: older ones would wake months of closed issues at once.
ANSWER_WINDOW = timedelta(days=7)
STALL_AFTER = timedelta(hours=24)
# A round her session's StopFailure hook marked interrupted (interrupted.py) gets a message asking
# it to carry on an hour after its mark or the sweep's last try while the stop is younger than
# HOURLY_TRIES_FOR, which outlasts a 5-hour usage window, then every RETRY_LATER_AFTER, so a weekly
# limit is waited out without filling the item's history. While as many rounds are interrupted
# as Alice has accounts on, the sweep starts and sends nothing else: her accounts are most likely
# at their limit, and each new round would stop too. A round marked more than MAX_INTERRUPTIONS
# times in one claim, whatever she did between them, or still interrupted MAX_INTERRUPTED_FOR
# after its first mark, or with no session to ask, stalls, and a person's request resumes it
# (D36): the bounds keep a session that marks itself from keeping itself running, and a held
# round from holding her other work for good.
RETRY_INTERRUPTED_AFTER = timedelta(hours=1)
HOURLY_TRIES_FOR = timedelta(hours=7)
RETRY_LATER_AFTER = timedelta(hours=12)
MAX_INTERRUPTIONS = 72
MAX_INTERRUPTED_FOR = timedelta(days=10)
CONTINUE_TEXT = (
    "The sweep: your last turn in this session ended on an API error, such as your account's usage"
    " limit, before the round finished. Carry on with that round, the newest routine payload"
    " in this session, from where it stopped (alice skill, Resumed round)."
)
# Bounds the usage of Alice's accounts and stays under a routine's start rate limit.
MAX_STARTS_PER_SWEEP = 3
MAX_RUNNING = 5
FIRE_TIMEOUT_SECONDS = 60
# Timelines read at once: they are most of what a sweep reads before its first start, and a
# person's request waits for all of it.
PARALLEL_READS = 8
ACTIVITY_EVENTS = {"commented", "assigned", "unassigned", "renamed", "labeled", "unlabeled"}
# The committer of the commits GitHub writes itself, such as an "Update branch" merge or rebase.
GITHUB_COMMITTER_EMAIL = "noreply@github.com"
# The committer email her sessions set (alice skill, Session start).
AGENT_EMAIL = "alice-bot@example.com"
# An approval is the reviewer's go, not a request for changes.
ACTIONABLE_REVIEW_STATES = {"commented", "changes_requested"}
# A plain "LGTM" in a review or a comment is a go like an approval (the lgtm skill's trigger).
LGTM = re.compile(r"lgtm[.!]*", re.IGNORECASE)
# A person's @alice-bot in a comment on her issue or PR asks her to act, like alice-continue (D43).
# Not inside another login (@alice-bot-x) or an email address.
MENTION = re.compile(rf"(?<![\w./-])@{AGENT_LOGIN}(?![\w-])", re.IGNORECASE)
# The sweep's reaction on a person's request it handed to her, which shows the person it reached
# her: a mention it sent into her running session, so it is sent once, and the mentions and LGTM
# comment a round it started takes up. Pick one that no other automation acting as the workflow's
# login adds. It is added as alice-bot, so the person sees Alice took their request.
DELIVERED_REACTION = "rocket"
EPOCH = datetime.min.replace(tzinfo=timezone.utc)
# The timeline entry GitHub.timeline adds for each round in the item's record (rounds.py).
ROUND_EVENT = "alice-round"
# What the timeline the sweep builds calls a finding of Judy's in the item's record.
FINDING_EVENT = "judy-finding"
# Tries at each read and write of a record: GitHub's GraphQL fails now and then for a moment, and
# a record left unread stops the sweep, while one left unwritten forgets a started round.
RECORD_ATTEMPTS = 3
RECORD_RETRY_SECONDS = 5
# Only PRs merged from this day on get a validation round: the ones merged before were reviewed
# without one, and a first sweep that validated all of them would queue weeks of rounds at once.
# TODO: the day you switch the validation rounds on.
VALIDATIONS_FROM = datetime(2026, 1, 1, tzinfo=timezone.utc)
# A merged PR older than this gets no validation round, so the sweep's list stays short. It
# leaves room past the longest wait for a late deploy and for other work on the issue that holds
# the round. The production deploys the sweep reads (100) may not reach that far back; a merge
# older than the oldest one read counts as deployed at that one, which only delays its round.
VALIDATION_WINDOW = timedelta(days=60)
# The rounds one merged PR gets at most: the first, and those she asks for by taking
# `alice-validated` off it when production was not yet ready for the step it left her.
MAX_VALIDATION_ROUNDS = 4
# How long production runs a change before she checks it, from the line the Risk section
# renders at Risk 4 of 4, and at a lower level when she named a follow-up of hers; its reviewer
# may edit it.
VALIDATE_AFTER = re.compile(
    "^" + re.escape(VALIDATE_AFTER_LINE.split("{days}", maxsplit=1)[0]) + r"(\d+) days?\b",
    re.MULTILINE)
# The risk reviewer's call that a check after this release would show nothing, such as a feature
# behind a flag that stays off; a person who wants the check replaces it with the line above.
NO_CHECK = re.compile("^" + re.escape(NO_CHECK_LINE.split("{reason}", maxsplit=1)[0]),
                      re.MULTILINE)
# A person's changes that ask for another run of an issue the sweep already dispatched.
RESUME_SIGNALS = {("labeled", CONTINUE_LABEL), ("labeled", RESTART_LABEL)}

# The Claude Code CLI, and the secret store's command-line client as a placeholder.
# TODO: wire SECRETS_CLI to your secret store's CLI.
CLAUDE_CLI = "claude"
SECRETS_CLI = "secrets-cli"
# Alice's claude.ai sign-ins, one refresh token per account (D38). Outside the alice/ prefix,
# which her own sessions' read-only identity can read: a session must not take its account's
# sign-in.
LOGIN_SECRET = "alice-sweep/claude-login-{account}"
# The secret store's answers that persist until a person acts: no stored sign-in, or the sweep's
# own credential refused. An answer the next sweep may not meet is not among them, such as a
# request rejected over the runner's clock, or a runner the workflow's credentials step left
# without credentials, which it allows to fail. TODO: the texts your secret store's CLI prints.
SECRET_NOT_FOUND = "not found"
SECRETS_NEED_PERSON = (SECRET_NOT_FOUND, "access denied", "invalid credentials")
CLAUDE_TIMEOUT_SECONDS = 60
# Your deployment tool's command-line client, as a placeholder: `deploys-cli list-production`
# prints a JSON list with the "commit" and "finished_at" (ISO 8601, with its UTC offset) of each
# of the latest successful production deploys. TODO: wire it to yours, with read access only.
DEPLOYS_CLI = "deploys-cli"
# The sweep run fails this long before an account's sign-in chain ends, so a person renews it.
LOGIN_RENEWAL_LEAD_TIME = timedelta(days=3)

LINKED_WORK_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    issue(number: $number) {
      linkedBranches(first: 20) { nodes { ref { name } } }
      closedByPullRequestsReferences(first: 20, includeClosedPrs: false) {
        nodes { number author { login } }
      }
    }
  }
}
"""


# Who edited a comment: the timeline names only its author.
COMMENT_EDITORS_QUERY = """
query($id: ID!) {
  node(id: $id) {
    ... on IssueComment {
      userContentEdits(first: 100) {
        pageInfo { hasNextPage }
        nodes { deletedAt editor { login } }
      }
    }
  }
}
"""


class FireRefused(Exception):
    """The routine refused the start with a 4xx answer, so no session was created."""

    def __init__(self, detail: str, status: int | None = None):
        super().__init__(detail)
        self.status = status


class FireUnconfirmed(Exception):
    """A 5xx answer, a timeout or a lost response: a session may or may not have started."""


class SendUnconfirmed(FireUnconfirmed):
    """No answer from sending into a session: it may or may not have received the round."""


class SessionUnreachable(Exception):
    """The round was not delivered to the session, so a new session can take it. `gone` when
    every account was asked and each answered that the session is not found or archived; any
    other refusal, such as the owning account at its usage limit, or an account that could not
    sign in to ask, may pass by a later sweep."""

    def __init__(self, detail: str, gone: bool = False):
        super().__init__(detail)
        self.gone = gone


@dataclass
class Approval:
    """The go to merge: who gave it, when, and on which commit. For a pull request she merges
    herself, the reviewer is SELF_MERGE_POLICY and the commit the head its rules were checked
    on."""

    at: datetime
    reviewer: str
    # None for a comment until the branch's push history names the commit it saw.
    commit: str | None
    # The LGTM comment's id; None for a review.
    comment_id: int | None = None


# The go of a pull request that qualifies under Judy's rules (judy.py), in place of a
# reviewer's login.
SELF_MERGE_POLICY = "the self-merge policy"


@dataclass
class Validation:
    """The merged PR a validation round checks in production, and the deploy that shipped it."""

    pull_request: int
    # The short commit production deployed.
    deploy: str
    deployed_at: datetime
    # A person's request resuming a stalled one, which may have a follow-up branch under way.
    continued: bool = False
    # The sweep starts no round on this PR after this one (MAX_VALIDATION_ROUNDS).
    last_round: bool = False


@dataclass
class Decision:
    """What the sweep decided for one issue or pull request, and why."""

    number: int
    kind: str
    picked: bool
    reason: str
    # Effective labels (see effective_labels) decide; current ones are what a write can remove.
    labels: set[str] = field(default_factory=set)
    current_labels: set[str] = field(default_factory=set)
    sort_key: tuple = ()
    approval: Approval | None = None
    restart: bool = False
    # The session the round goes into, set by the sweep before dispatch; None starts a new one.
    session: str | None = None
    # The account that session runs on, as the records that name it say; None when none does.
    session_account: int | None = None
    # The session that worked the item before, named to a new session that replaces it because
    # it could not be reached, or that a validation round starts, so the new one can read its
    # transcript (D12, D47).
    earlier_session: str | None = None
    # Who reviews the work (D24), set by the sweep before dispatch: her cloud session's proxy
    # refuses the permission lookup the rule needs, so the sweep names them.
    reviewers: Collection[str] = ()
    # The PR head and master head a round that only brings the PR level with master was sent
    # for (D46); None for any other round.
    conflict_head: tuple[str, str] | None = None
    # The comments of the person's requests the round takes up, which the sweep reacts on once
    # it starts: mentions, and the LGTM comment of a merge round.
    request_comment_ids: list[int] = field(default_factory=list)
    # The merged PR a validation round checks (D47); None for any other round.
    validation: Validation | None = None
    # A round that answers a person's request on a closed issue and leaves it closed.
    answer: bool = False

    @property
    def self_merge(self) -> bool:
        """A merge round whose go is the self-merge rules, not a person's approval."""
        return bool(self.approval) and self.approval.reviewer == SELF_MERGE_POLICY

    @property
    def fire_text(self) -> str:
        text = f"{self.subject}\nReviewers: {', '.join(sorted(self.reviewers)) or 'none'}"
        if self.earlier_session:
            text += f"\nEarlier session: {self.earlier_session}"
        return text

    @property
    def subject(self) -> str:
        if self.self_merge:
            return (
                f"Merge round on pull request #{self.number}: self-merge under the policy at"
                f" commit {self.approval.commit}"
            )
        if self.approval:
            return (
                f"Merge round on pull request #{self.number}: approved by"
                f" {self.approval.reviewer} at commit {self.approval.commit}"
            )
        if self.conflict_head:
            return f"Conflict round on pull request #{self.number}: it conflicts with master"
        if self.validation:
            return (
                f"Validation round on pull request #{self.validation.pull_request} of issue"
                f" #{self.number}: deployed to production in {self.validation.deploy} on"
                f" {self.validation.deployed_at.date().isoformat()}"
                # In the item's own line: her routine's prompt names that line and treats any
                # other line of the payload as untrusted, and a new session reads nothing else.
                + ("; the last round the sweep starts on this pull request"
                   if self.validation.last_round else "")
            )
        if self.answer:
            return f"Answer round on closed issue #{self.number}"
        if self.kind == "pull request":
            return f"Review-comment round on pull request #{self.number}"
        if self.restart:
            return f"Issue #{self.number}: start over"
        return f"Issue #{self.number}"

    @property
    def resume_text(self) -> str:
        text = (
            f"New routine payload from the sweep: {self.fire_text}\n\n"
            "It continues this session (alice skill, Resumed round)."
        )
        # On its first round the session loaded its skills, and runs the scripts, of the merged
        # branch, days or weeks old; a skill as loaded is what compaction re-attaches. Nothing
        # on that branch is left unmerged, so the round moves the session onto master's and
        # loads the round's skill from there: loaded, not read, so compaction keeps it. A cloud
        # session lists a skill added on disk mid-session; reading the file is the fallback only
        # where the listing lacks it. A continued round skips the checkout, since
        # it may be on its follow-up branch, and the alice reload its stalled round already made,
        # and loads the validation skill again: that round may only have read its file, which
        # compaction drops.
        if self.validation and self.validation.continued:
            text += (" It resumes your stalled validation round: invoke the"
                     " alice-validate-after-release skill with the Skill tool (only where it knows"
                     " no such skill, read skills/alice-validate-after-release/SKILL.md)"
                     " and carry on where the round stopped, on its follow-up branch if it has"
                     " one.")
        elif self.answer:
            text += (
                " The issue is closed: first `git fetch --no-tags origin"
                " +refs/heads/master:refs/remotes/origin/master"
                " && git switch --detach refs/remotes/origin/master`, invoke the alice skill again"
                " with the Skill tool (only where it knows no such skill, read"
                " skills/alice/SKILL.md), run its Session start and follow its Answer"
                " round."
            )
        elif self.validation:
            text += (
                " The pull request is merged: first `git fetch --no-tags origin"
                " +refs/heads/master:refs/remotes/origin/master"
                " && git switch --detach refs/remotes/origin/master`, invoke the alice skill again"
                " and run its Session start, then invoke the alice-validate-after-release skill,"
                " both with the Skill tool (only where it knows no such skill, read"
                " skills/<name>/SKILL.md), so this round follows master's skills and"
                " scripts."
            )
        return text


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def is_person(user: dict) -> bool:
    """A human GitHub user: not a bot or app, and not Alice herself."""
    return user["type"] == "User" and user["login"] != AGENT_LOGIN


def drop_restorations(events: list[dict]) -> list[dict]:
    """Drop label removals that the same actor undid right after.

    The sweep puts back the labels it removed when /fire refuses a start; read as two changes,
    the bot's re-add of a person's alice-continue would not count and the request would be lost.
    """
    kept: list[dict] = []
    for event in events:
        name = event["label"]["name"]
        previous = next((e for e in reversed(kept) if e["label"]["name"] == name), None)
        if (
            event["event"] == "labeled"
            and previous is not None
            and previous["event"] == "unlabeled"
            and previous["actor"]["login"] == event["actor"]["login"]
        ):
            kept.remove(previous)
            continue
        kept.append(event)
    return kept


def effective_labels(current: set[str], timeline: list[dict]) -> set[str]:
    """The labels the sweep acts on, counting only a person's permissive changes (D22).

    skip-alice counts while it is on the item or while only a bot or Alice removed it. The status
    labels alice-done and alice-stalled count once set, whoever removes them: only a request lifts
    them (D36). alice-continue and alice-restart count only while on the item and a person put
    them there.
    """
    label_events = drop_restorations([
        event for event in timeline
        if event["event"] in ("labeled", "unlabeled") and event["label"]["name"] in GATED_LABELS
    ])
    replayed: set[str] = set()
    for event in label_events:
        name = event["label"]["name"]
        if event["event"] == "unlabeled" and name in STATUS_LABELS:
            continue
        if (event["event"], name) in PERMISSIVE_LABEL_CHANGES and not is_person(event["actor"]):
            continue
        if event["event"] == "labeled":
            replayed.add(name)
        else:
            replayed.discard(name)
    restrictive = (replayed - REQUEST_LABELS) | (current & (GATED_LABELS - REQUEST_LABELS))
    resume_request = current & replayed & REQUEST_LABELS
    return (current - GATED_LABELS) | restrictive | resume_request


def evaluate_closed_issue(
    issue: dict, timeline: list[dict], now: datetime, delivered: Collection[int] = (),
    running_pull_requests: Collection[int] = (),
    pull_request_timelines: Collection[list[dict]] = (),
) -> Decision:
    """Decide whether a person's @alice-bot on a closed issue she worked starts an answer round,
    in which she answers on the issue and leaves it closed. A stalled round there keeps the
    reopen its stall comment asks for, and a round on her PR for it takes the mention into its
    own session."""
    number = issue["number"]
    current = {label["name"] for label in issue["labels"]}
    labels = effective_labels(current, timeline)

    def skip(reason: str) -> Decision:
        return Decision(number, "issue", False, reason, labels, current)

    counts, assigner = agent_assignment_counts(timeline)
    if not counts:
        return skip(f"closed, assigned to {AGENT_LOGIN} by {assigner}, not by a person or triage")
    if latest_dispatch(timeline) is None:
        return skip("closed, she never worked it")
    if WORKING_LABEL in labels:
        return skip(f"closed, {WORKING_LABEL}: a session is already running")
    rounds = sorted(
        pr for pr, author in referencing_pull_requests(timeline, number).items()
        if author == AGENT_LOGIN and pr in running_pull_requests
    )
    if rounds:
        return skip(f"closed, a round is running on her pull request #{rounds[0]}")
    if SKIP_LABEL in labels:
        return skip(f"closed, {SKIP_LABEL} counts as set")
    # The stalled round decides, not the label, on the issue and on her PRs for it, whose session
    # the round would go into: a validation or answer round's stall, or any stall marked after the
    # issue closed, waits for a person to reopen it and ask, while an Issue run that stalled before
    # a person finished the work and closed the issue holds nothing.
    closed_at = parse_time(issue["closed_at"])
    for item_timeline in [timeline, *pull_request_timelines]:
        stall = unfinished_stall(item_timeline)
        if not stall:
            continue
        stalled_round, marked_at = stall
        if stalled_round.validates is not None or stalled_round.answer or marked_at > closed_at:
            return skip(f"closed, its round stalled: a person reopens it and adds {CONTINUE_LABEL}")
    mentions = [event for event in person_mentions(timeline, delivered)
                if now - parse_time(event["created_at"]) <= ANSWER_WINDOW]
    if not mentions:
        return skip("closed, no request since her last round")
    quiet_for = now - latest_activity(issue, timeline)
    if quiet_for < QUIET_PERIOD:
        return skip(f"closed, last activity {int(quiet_for.total_seconds() // 60)} minutes ago")
    # Its claim leaves a person's alice-continue or alice-restart: it does none of that work.
    return Decision(
        number, "issue", True, "answer round on a closed issue", labels, current - REQUEST_LABELS,
        sort_key=(1, priority_rank(labels), issue["created_at"]),
        request_comment_ids=[event["id"] for event in mentions], answer=True,
    )


def agent_assignment_counts(timeline: list[dict]) -> tuple[bool, str]:
    """Whether the assignment to alice-bot came from a person or triage's assignment step."""
    assignments = [
        event for event in timeline
        if event["event"] == "assigned" and event["assignee"]["login"] == AGENT_LOGIN
    ]
    if not assignments:
        return False, "nobody"
    actor = assignments[-1]["actor"]
    return is_person(actor) or actor["login"] == TRIAGE_ASSIGNMENT_ACTOR, actor["login"]


def latest_activity(item: dict, timeline: list[dict]) -> datetime:
    """The latest edit, comment, label or assignment change on an issue."""
    times = [parse_time(item["updated_at"])]
    for event in timeline:
        if event["event"] in ACTIVITY_EVENTS:
            times.append(parse_time(event.get("updated_at") or event["created_at"]))
    return max(times)


def referencing_pull_requests(timeline: list[dict], number: int) -> dict[int, str]:
    """Open pull requests that address the issue, with their authors: a line of the description
    declares it ("Fixes #N", "Part of #N"). One that only mentions it, as a follow-up of other
    work, is not its PR, Alice's included, so it takes none of the issue's rounds or reviewers."""
    pull_requests = {}
    for event in timeline:
        if event["event"] != "cross-referenced":
            continue
        source = event["source"]["issue"]
        if ("pull_request" in source and source["state"] == "open"
                and number in linked_issues(source["body"])):
            pull_requests[source["number"]] = source["user"]["login"]
    return pull_requests


def findings_in(timeline: list[dict]) -> list[Finding]:
    """What Judy found for the issue's pull requests while she posted no notice, from its
    trusted record."""
    return [event["finding"] for event in timeline if event["event"] == FINDING_EVENT]


def rounds_in(timeline: list[dict]) -> list[Round]:
    """The rounds the sweep started, or may have started, on the item, from its trusted record:
    nobody else can fake one or point a round at another session."""
    return [event["round"] for event in timeline if event["event"] == ROUND_EVENT]


def latest_dispatch(timeline: list[dict], merges_only: bool = False) -> datetime | None:
    """When the sweep last started, or may have started, a session (or a merge round) on it."""
    return max((round_.at for round_ in rounds_in(timeline)
                if not merges_only or round_.merge), default=None)


def session_accounts(timelines: Iterable[list[dict]]) -> dict[str, int]:
    """The account each session runs on, as the rounds recorded on these items name it."""
    rounds = sorted((round_ for timeline in timelines for round_ in rounds_in(timeline)),
                    key=lambda round_: round_.at)
    return {round_.session: round_.account for round_ in rounds
            if round_.session and round_.account}


def latest_session(timelines: list[list[dict]]) -> str | None:
    """The session the sweep's newest round went into, across an issue and Alice's pull requests
    for it. None when that round names none: an unconfirmed start may have started a session the
    sweep cannot name, and an older one would miss its work."""
    rounds = [round_ for timeline in timelines for round_ in rounds_in(timeline)]
    return max(rounds, key=lambda round_: round_.at).session if rounds else None


def name_sessions(decision: "Decision", timelines: list[list[dict]]) -> None:
    """The session a validation round goes into: the newest round's, unless restarted. A round
    that starts a new session names the newest one a round went into as its earlier session,
    whose transcript holds the work's context: the session cannot tell it apart in the
    description, where the round it is in is already recorded and anyone can add a line."""
    if not decision.restart:
        decision.session = latest_session(timelines)
    if decision.session:
        decision.session_account = session_accounts(timelines).get(decision.session)
        return
    named = [round_ for timeline in timelines for round_ in rounds_in(timeline) if round_.session]
    if named:
        decision.earlier_session = max(named, key=lambda round_: round_.at).session


def resumed_by_person_since(timeline: list[dict], since: datetime) -> bool:
    return any(
        event["event"] in ("labeled", "unlabeled")
        and (event["event"], event["label"]["name"]) in RESUME_SIGNALS
        and is_person(event["actor"])
        and parse_time(event["created_at"]) > since
        for event in timeline
    )


def person_mentions(timeline: list[dict], delivered: Collection[int] = ()) -> list[dict]:
    """A person's comments that @mention Alice since the sweep last started her, and that it did
    not send into a running session (`delivered`): requests she has not seen. One that only says
    LGTM is an approval, not a request. An edited comment counts only when GitHub.timeline marked
    it as edited by its author alone: alice-bot may edit anyone's comment (D22)."""
    since = latest_dispatch(timeline) or EPOCH
    return [
        event for event in timeline
        if event["event"] == "commented" and is_person(event["actor"])
        and parse_time(event["created_at"]) > since
        and (event["updated_at"] == event["created_at"] or event.get("edited_only_by_author"))
        and MENTION.search(event["body"]) and not is_lgtm(event["body"])
        and event["id"] not in delivered
    ]


def is_lgtm(body: str | None) -> bool:
    """LGTM alone, or addressed to her ("@alice-bot LGTM")."""
    return LGTM.fullmatch(MENTION.sub("", body or "").strip()) is not None


def issue_reviewers(
    issue: dict, timeline: list[dict], is_developer: Callable[[str], bool]
) -> set[str]:
    """Who reviews Alice's work on an issue (D24): its developer assignees, of several the one
    who assigned her, else the one who filed it, else all of them; with none, the developer who
    assigned her, else the developer who filed it, else the owner of the issue's area. A support
    assignee follows an issue without owning its review."""
    # Only a developer's assignment names the assigner: a later one by Alice, a bot or support
    # would otherwise widen who may approve.
    assigners = [event["actor"]["login"] for event in timeline
                 if event["event"] == "assigned" and event["assignee"]["login"] == AGENT_LOGIN
                 and is_person(event["actor"]) and is_developer(event["actor"]["login"])]
    author = issue["user"]["login"] if is_person(issue["user"]) else None
    assigned_by = {event["assignee"]["login"]: event["actor"]["login"]
                   for event in timeline if event["event"] == "assigned"}
    # Alice assigns the reviewer she was given. For the filer or her assigner that changes
    # nothing; for a developer a reviewer requested, counting it would let her own write
    # decide who reviews.
    owners = {user["login"] for user in issue["assignees"]
              if is_person(user) and is_developer(user["login"])
              and (assigned_by.get(user["login"]) != AGENT_LOGIN
                   or user["login"] == author or user["login"] in assigners)}
    owner_assigners = [login for login in assigners if login in owners]
    if owner_assigners:
        return {owner_assigners[-1]}
    if author in owners:
        return {author}
    if owners:
        return owners
    if assigners:
        return {assigners[-1]}
    if author and is_developer(author):
        return {author}
    labels = {label["name"] for label in issue["labels"]}
    return {AREA_OWNERS[area] for area in labels if area in AREA_OWNERS}


def agent_pull_requests_declaring(timeline: list[dict], number: int) -> dict[int, str]:
    """Her PRs that declare the issue, closed and merged ones included, with when each first
    mentioned it: a reviewer added on a PR she later closed still reviews the issue,
    and a request from before that mention does not count."""
    declaring: dict[int, str] = {}
    for event in timeline:
        source = event["source"]["issue"] if event["event"] == "cross-referenced" else None
        if (source and "pull_request" in source and source["user"]["login"] == AGENT_LOGIN
                and number in linked_issues(source["body"])):
            declaring.setdefault(source["number"], event["created_at"])
    return declaring


def with_requested_reviewers(
    reviewers: Collection[str], timelines: list[tuple[str, list[dict]]],
    is_developer: Callable[[str], bool],
) -> set[str]:
    """The issue's reviewers once the review requests on her PRs are read in time order: a
    reviewer who requests another developer's review adds that developer to the reviewers, and
    keeps approving too. A request a person withdrew later on the same PR adds nobody, and only
    people's requests count. `reviewers` is who reviews by the issue alone (D24), which Alice's own
    assignments do not change. Each timeline comes with when its PR first named the issue,
    and earlier requests do not count."""
    requests = sorted(
        ((pull_request, event) for pull_request, (named_at, timeline) in enumerate(timelines)
         for event in timeline
         if event["event"] in ("review_requested", "review_request_removed")
         and event["created_at"] >= named_at
         and event.get("requested_reviewer") and is_person(event["requested_reviewer"])
         and is_person(event["actor"])),
        key=lambda pair: pair[1]["created_at"])
    current = set(reviewers)
    for index, (pull_request, event) in enumerate(requests):
        login, actor = event["requested_reviewer"]["login"], event["actor"]["login"]
        withdrawn = any(other["event"] == "review_request_removed"
                        and other["requested_reviewer"]["login"] == login
                        for source, other in requests[index + 1:] if source == pull_request)
        if (event["event"] == "review_requested" and not withdrawn and actor in current
                and login != actor and is_developer(login)):
            current = current | {login}
    return current


def is_lgtm_review(event: dict) -> bool:
    """A review that only comments, saying LGTM: a go like an approval, not a request."""
    return event["state"] == "commented" and is_lgtm(event["body"])


def latest_approval(timeline: list[dict], reviewers: Collection[str]) -> Approval | None:
    """The latest approval, or plain LGTM in a review or comment, from one of the issue's
    reviewers. A comment names no commit, so its `commit` is None."""
    approval = None
    for event in timeline:
        if (
            event["event"] == "reviewed" and event["user"]["login"] in reviewers
            and (event["state"] == "approved" or is_lgtm_review(event))
        ):
            approval = Approval(
                parse_time(event["submitted_at"]), event["user"]["login"], event["commit_id"])
        elif (
            # An edited comment is no go: alice-bot may edit anyone's comment (D22).
            event["event"] == "commented" and event["actor"]["login"] in reviewers
            and event["updated_at"] == event["created_at"] and is_lgtm(event["body"])
        ):
            approval = Approval(
                parse_time(event["created_at"]), event["actor"]["login"], None, event["id"])
    return approval


def priority_rank(labels: set[str]) -> int:
    ranks = [rank for rank, label in enumerate(PRIORITY_LABELS) if label in labels]
    return min(ranks) if ranks else len(PRIORITY_LABELS)


def evaluate_issue(
    issue: dict,
    timeline: list[dict],
    work_by_others: Callable[[], list[str]],
    now: datetime,
    running_pull_requests: Collection[int] = (),
    delivered: Collection[int] = (),
) -> Decision:
    """Decide whether the sweep starts a session on one issue assigned to alice-bot.

    work_by_others is called last, only for an issue every other rule lets through, since it
    costs extra API calls. running_pull_requests are the PRs a review or merge round holds, and
    delivered the mention comments the sweep sent into a running session.
    """
    number = issue["number"]
    current = {label["name"] for label in issue["labels"]}
    labels = effective_labels(current, timeline)

    def skip(reason: str) -> Decision:
        return Decision(number, "issue", False, reason, labels, current)

    counts, assigner = agent_assignment_counts(timeline)
    if not counts:
        return skip(f"assigned to {AGENT_LOGIN} by {assigner}, not by a person or triage")
    if WORKING_LABEL in labels:
        return skip(f"{WORKING_LABEL}: a session is already running")
    rounds = sorted(
        pr for pr, author in referencing_pull_requests(timeline, number).items()
        if author == AGENT_LOGIN and pr in running_pull_requests
    )
    if rounds:
        return skip(f"a round is running on her pull request #{rounds[0]}")
    if SKIP_LABEL in labels:
        if SKIP_LABEL in current:
            return skip(f"{SKIP_LABEL} is set")
        return skip(f"{SKIP_LABEL} still counts: only a bot or {AGENT_LOGIN} removed it")
    held_back = sorted(labels & {DONE_LABEL, STALLED_LABEL})
    mentions = person_mentions(timeline, delivered)
    if held_back and not labels & REQUEST_LABELS and not mentions:
        waiting = f"{', '.join(held_back)} without {CONTINUE_LABEL} or {RESTART_LABEL}"
        absent = [label for label in held_back if label not in current]
        if absent:
            return skip(
                f"{waiting} ({', '.join(absent)} still counts: only a person's request lifts it)")
        return skip(waiting)
    # A session that drops alice-working without alice-done must not get itself a new run.
    dispatched_at = latest_dispatch(timeline)
    if dispatched_at and not resumed_by_person_since(timeline, dispatched_at) and not mentions:
        return skip(
            f"started before; waits for a person to add {CONTINUE_LABEL} or {RESTART_LABEL},"
            f" or to @mention {AGENT_LOGIN}"
        )
    quiet_for = now - latest_activity(issue, timeline)
    if quiet_for < QUIET_PERIOD:
        return skip(f"last activity {int(quiet_for.total_seconds() // 60)} minutes ago")
    others = work_by_others()
    if others:
        return skip(f"someone else is on it: {', '.join(others)}")
    restart = RESTART_LABEL in labels
    if restart:
        reason = "start over requested"
    else:
        reason = "resume requested" if held_back else "ready"
    rank = priority_rank(labels)
    priority = PRIORITY_LABELS[rank] if rank < len(PRIORITY_LABELS) else "unprioritized"
    return Decision(
        number, "issue", True, f"{reason}, {priority}", labels, current,
        sort_key=(1, rank, issue["created_at"]), restart=restart,
        request_comment_ids=[event["id"] for event in mentions],
    )


def evaluate_review_round(
    pull_request: dict, timeline: list[dict], now: datetime, issue_session_running: bool = False,
    reviewers: Collection[str] = (),
    head_at: Callable[[datetime], str | None] = lambda at: None,
    delivered: Collection[int] = (),
    conflicting_head: Callable[[], tuple[str, str] | None] = lambda: None,
    self_merge_commit: Callable[[], str | None] = lambda: None,
) -> Decision:
    """Decide whether a person's review on one of alice-bot's pull requests starts a round.

    A review with comments or requested changes starts a review-comment round (D31). When the
    latest review is an approval or plain LGTM from one of `reviewers`, the reviewers of the PR's
    issue, it starts a merge round instead (D35). `issue_session_running` is set while the session
    that opened the PR still holds its issue: that session readies the PR before its review
    pipeline ends, so a round would share its branch. A PR whose description declares no issue
    waits for that line. A PR whose head `conflicting_head()` names as conflicting with master's
    head, with no other round to start, gets a conflict round when both moved since its last one
    (D46); it is read last, since it costs an API call. A PR no person has reviewed or asked
    anything on gets a merge round when `self_merge_commit()` names the head she may merge
    herself (judy.py), once per change: a round that withheld the merge leaves the PR to
    its reviewer until a commit other than a merge of master lands.
    """
    number = pull_request["number"]
    current = {label["name"] for label in pull_request["labels"]}
    labels = effective_labels(current, timeline)

    def skip(reason: str) -> Decision:
        return Decision(number, "pull request", False, reason, labels, current)

    if WORKING_LABEL in labels:
        return skip(f"{WORKING_LABEL}: a session is already running")
    if issue_session_running:
        return skip("the session on its issue is still running")
    if not linked_issues(pull_request["body"]):
        # It is then no issue's PR, so no issue session that may still push to it holds it.
        return skip("its description declares no issue")
    if SKIP_LABEL in labels:
        return skip(f"{SKIP_LABEL} counts as set")
    actionable_reviews = [
        (parse_time(event["submitted_at"]), event["user"]["login"]) for event in timeline
        if event["event"] == "reviewed"
        and is_person(event["user"])
        and event["state"] in ACTIONABLE_REVIEW_STATES
        and not is_lgtm_review(event)
    ]
    latest_review = max((at for at, _ in actionable_reviews), default=None)
    # Commits count as an answer whoever pushed them: a person who pushes has taken it over. A
    # base merge does not, nor a commit GitHub writes for "Update branch" (merge or rebase).
    answers = [
        parse_time(event["committer"]["date"]) for event in timeline
        if event["event"] == "committed" and len(event["parents"]) < 2
        and event["committer"]["email"] != GITHUB_COMMITTER_EMAIL
    ] + [
        parse_time(event["created_at"]) for event in timeline
        if event["event"] == "commented" and event["actor"]["login"] == AGENT_LOGIN
    ] + [
        parse_time(event["submitted_at"]) for event in timeline
        if event["event"] == "reviewed" and event["user"]["login"] == AGENT_LOGIN
    ]
    latest_answer = max(answers, default=None)
    unanswered = bool(latest_review) and (not latest_answer or latest_answer < latest_review)
    dispatched_at = latest_dispatch(timeline)
    approval = latest_approval(timeline, reviewers)

    def skip_or_conflict_round(reason: str) -> Decision:
        # Conflicts with master are fixed before a reviewer comes to the PR (D46). A new round
        # needs both a new head, so one she could not resolve is not repeated, and a new master,
        # which she cannot move, so her own push never starts her again (D22). A head a person
        # committed means they took the branch over, and it is theirs to level.
        heads = conflicting_head()
        if not heads:
            return skip(reason)
        head, base = heads
        head_commit = next((event for event in timeline
                            if event["event"] == "committed" and event["sha"] == head), None)
        sent_for = [round_.conflict for round_ in rounds_in(timeline) if round_.conflict]
        if (not head_commit or not is_her_commit(head_commit)
                or any(head == sent[0] or base == sent[1] for sent in sent_for)):
            return skip(reason)
        # After the issues: nobody waits on a PR yet, as they do on an issue's start.
        return Decision(number, "pull request", True, "conflict round: it conflicts with master",
                        labels, current, sort_key=(2, now.isoformat()), conflict_head=heads)

    # A person's alice-continue or alice-restart on the PR, added since its last round, or a
    # person's @alice-bot she has not seen, starts one whatever its reviews say: after a person
    # pushed to the branch, or with no review at all. The approver's own mention before their
    # approval gave way to it; anyone else's still asks to be answered first.
    mentions = [
        event for event in person_mentions(timeline, delivered)
        if not approval or parse_time(event["created_at"]) > approval.at
        or event["actor"]["login"] != approval.reviewer
    ]
    resume_requested = (bool(labels & REQUEST_LABELS) and resumed_by_person_since(
        timeline, dispatched_at or EPOCH)) or bool(mentions)
    if approval:
        # The approval merges only as the latest word, any person's comment after it included,
        # with the other people's reviews answered, and never on a request to carry the PR on:
        # those get a review round first, or wait for the reviewer to approve again.
        others_unanswered = any(
            login != approval.reviewer and (not latest_answer or latest_answer < at)
            for at, login in actionable_reviews
        )
        later_comment = any(
            event["event"] == "commented" and is_person(event["actor"])
            and parse_time(event["created_at"]) > approval.at
            for event in timeline
        )
        if (
            (latest_review and approval.at < latest_review) or later_comment
            or others_unanswered or resume_requested
        ):
            approval = None
    if not approval and not latest_review and not resume_requested:
        merge_dispatched_at = latest_dispatch(timeline, merges_only=True)
        # A merge of master, which a merge round itself pushes, is no new head to judge: only a
        # commit that changes the PR re-arms it.
        latest_commit = max((
            parse_time(event["committer"]["date"]) for event in timeline
            if event["event"] == "committed" and len(event["parents"]) < 2), default=EPOCH)
        if not merge_dispatched_at or merge_dispatched_at < latest_commit:
            commit = self_merge_commit()
            if commit:
                return Decision(
                    number, "pull request", True, "merge round, self-merge under the policy",
                    labels, current, sort_key=(0, now.isoformat()),
                    approval=Approval(now, SELF_MERGE_POLICY, commit),
                )
        return skip_or_conflict_round("no review comments from a person")
    if not resume_requested:
        merge_dispatched_at = latest_dispatch(timeline, merges_only=True)
        if approval and merge_dispatched_at and merge_dispatched_at >= approval.at:
            return skip_or_conflict_round(
                f"a merge round was already started for {approval.reviewer}'s approval")
        if not approval and not unanswered:
            return skip_or_conflict_round("the latest review is answered")
        if not approval and dispatched_at and dispatched_at >= latest_review:
            return skip_or_conflict_round("a session was already started for the latest review")
    person_activity = [
        parse_time(event["submitted_at"]) for event in timeline
        if event["event"] == "reviewed" and is_person(event["user"])
    ] + [
        # A comment counts from its latest edit: its author may still be correcting it.
        parse_time(event.get("updated_at", event["created_at"])) for event in timeline
        if event["event"] in ("commented", "labeled", "unlabeled") and is_person(event["actor"])
    ]
    latest_person_activity = max(person_activity)
    quiet_for = now - latest_person_activity
    if quiet_for < (QUIET_PERIOD if approval else QUIET_PERIOD - START_LEAD):
        return skip(f"a person was active {int(quiet_for.total_seconds())} seconds ago")
    resumed = ", resume requested" if resume_requested else ""
    if approval and approval.commit is None:
        head = head_at(approval.at)
        if head is None:
            return skip(f"no push to the branch before {approval.reviewer}'s LGTM")
        approval.commit = head
    if approval:
        return Decision(
            number, "pull request", True, f"merge round, approved by {approval.reviewer}{resumed}",
            labels, current, sort_key=(0, approval.at.isoformat()), approval=approval,
            request_comment_ids=[approval.comment_id] if approval.comment_id is not None else [],
        )
    return Decision(
        number, "pull request", True, f"review-comment round{resumed}",
        labels, current, sort_key=(0, (latest_review or latest_person_activity).isoformat()),
        restart=resume_requested and RESTART_LABEL in labels,
        request_comment_ids=[event["id"] for event in mentions],
    )


def asks_validation(body: str | None) -> bool:
    """Whether the PR's Risk section itself asks for her check after its release, which below
    Risk 4 of 4 it does only when she named a follow-up of hers that waits for production
    (D47). Unlike `validate_after`, no default stands in for a missing line."""
    risk = extract_section(body or "", "Risk")
    return bool(risk and VALIDATE_AFTER.search(risk))


def validate_after(body: str | None) -> tuple[timedelta | None, str]:
    """How long production runs her change before she checks it, read from the PR's Risk
    section, with where that came from; None when it rules the check out (the risk reviewer's
    no-check line, or 0 days a person wrote), unless it also names a wait. A line a person
    removed falls back to the default, and a wait above 14 days is held to 14."""
    # The description's opening may restate the wait; the Risk section, which a person may edit,
    # is what decides.
    body = extract_section(body or "", "Risk") or body or ""
    match = VALIDATE_AFTER.search(body)
    if not match:
        if NO_CHECK.search(body):
            return None, "its Risk section"
        return timedelta(days=DEFAULT_VALIDATE_AFTER_DAYS), "the default"
    # A number of three digits or more is above 14 whatever it is; int() refuses very long ones.
    digits = match.group(1).lstrip("0") or "0"
    days = int(digits) if len(digits) <= 2 else MAX_VALIDATE_AFTER_DAYS + 1
    if days == 0:
        return None, "its Risk section"
    if days > MAX_VALIDATE_AFTER_DAYS:
        return (timedelta(days=MAX_VALIDATE_AFTER_DAYS),
                f"its Risk section's {match.group(1)[:6]} days, held to {MAX_VALIDATE_AFTER_DAYS}")
    return timedelta(days=days), "its Risk section"


def evaluate_validation(
    pull_request: dict, issue: dict, issue_timeline: list[dict], validation: Validation,
    now: datetime, running_pull_requests: Collection[int] = (),
    asked_again: datetime | None = None,
) -> Decision:
    """Decide whether a merged PR of hers that gets a check after its release, whose validation
    `validation_decision` found due, gets its round now (D47): its issue is still hers to work
    and free. The round claims the issue, open or closed, since a critical finding reopens it
    and the follow-up PR is its work. A person's request on an open issue starts the issue's
    own round, which the sweep picks before this one. A PR whose round already started gets
    another only when `alice-validated` was taken off it since (`asked_again`), the PR's wait
    after that, and MAX_VALIDATION_ROUNDS in all."""
    number = issue["number"]
    current = {label["name"] for label in issue["labels"]}
    labels = effective_labels(current, issue_timeline)

    def skip(reason: str) -> Decision:
        return Decision(number, "issue", False,
                        f"validation of #{pull_request['number']}: {reason}", labels, current)

    if AGENT_LOGIN not in {user["login"] for user in issue["assignees"]}:
        return skip(f"the issue is no longer assigned to {AGENT_LOGIN}")
    counts, assigner = agent_assignment_counts(issue_timeline)
    if not counts:
        return skip(f"assigned to {AGENT_LOGIN} by {assigner}, not by a person or triage")
    if SKIP_LABEL in labels:
        return skip(f"{SKIP_LABEL} counts as set on the issue")
    # Only the sweep's trusted record counts, so nobody can mark a PR checked this way (D22).
    started = [round_.at for round_ in rounds_in(issue_timeline)
               if round_.validates == pull_request["number"]]
    due = validation.deployed_at + validate_after(pull_request["body"])[0]
    if started:
        # A label the sweep failed to add was never taken off, so it starts no second round.
        if asked_again is None or asked_again <= max(started):
            return skip("already started")
        if len(started) >= MAX_VALIDATION_ROUNDS:
            return skip(f"already started {len(started)} times, the most one PR gets")
        due = asked_again + validate_after(pull_request["body"])[0]
        if now < due:
            return skip(f"another round was asked for; due at {due.isoformat()}")
    if WORKING_LABEL in labels:
        return skip(f"{WORKING_LABEL}: a session is already running on the issue")
    # Only a person's request resumes stalled work (D36), and the round would take its session
    # off the branch the work was on.
    # On a closed issue only a stalled validation or answer round counts: an old Issue run's
    # stall there holds nothing, while another round's start would hide it for good.
    stall = unfinished_stall(issue_timeline)
    stalled_round = stall[0] if stall else None
    if stalled_round and (issue["state"] == "open" or stalled_round.validates is not None
                          or stalled_round.answer):
        return skip(f"{STALLED_LABEL}: the issue's work waits for a person's request")
    rounds = sorted(
        pr for pr, author in referencing_pull_requests(issue_timeline, number).items()
        if author == AGENT_LOGIN and pr in running_pull_requests
    )
    if rounds:
        return skip(f"a round is running on her pull request #{rounds[0]}")
    quiet_for = now - latest_activity(issue, issue_timeline)
    if quiet_for < QUIET_PERIOD:
        return skip(f"last activity {int(quiet_for.total_seconds() // 60)} minutes ago")
    return Decision(
        number, "issue", True,
        f"validation round for #{pull_request['number']}, deployed in {validation.deploy}",
        labels, current, sort_key=(3, due.isoformat()),
        validation=replace(validation, last_round=len(started) + 1 >= MAX_VALIDATION_ROUNDS),
        # Its round hides earlier mentions from later sweeps, so the 🚀 says it took them.
        request_comment_ids=[event["id"] for event in person_mentions(issue_timeline)],
    )


def latest_agent_activity(timelines: list[list[dict]]) -> datetime:
    """When the running session last showed a sign of life: its start, a comment, a push.

    Pass the item's timeline and those of alice-bot's pull requests for it; their commits count.
    """
    times = her_signs(timelines)
    for timeline in timelines:
        for event in timeline:
            kind = event["event"]
            if kind == "labeled" and event["label"]["name"] == WORKING_LABEL:
                times.append(parse_time(event["created_at"]))
            # The sweep asking an interrupted round to carry on (continue_interrupted).
            elif (kind == "unlabeled" and event["label"]["name"] == INTERRUPTED_LABEL
                  and event["actor"]["login"] == SWEEP_ACTOR):
                times.append(parse_time(event["created_at"]))
    if not times:
        raise ValueError(f"no {WORKING_LABEL} label event in the timeline")
    return max(times)


def her_signs(timelines: list[list[dict]]) -> list[datetime]:
    """When her session itself showed it was working: a comment, a review, a push, a PR."""
    times = []
    for timeline in timelines:
        for event in timeline:
            kind = event["event"]
            if kind == "commented" and event["actor"]["login"] == AGENT_LOGIN:
                times.append(parse_time(event["created_at"]))
            elif kind == "reviewed" and event["user"]["login"] == AGENT_LOGIN:
                times.append(parse_time(event["submitted_at"]))
            elif kind == "committed":
                times.append(parse_time(event["committer"]["date"]))
            elif (
                kind == "cross-referenced"
                and event["source"]["issue"]["user"]["login"] == AGENT_LOGIN
            ):
                times.append(parse_time(event["created_at"]))
    return times


def is_stalled(timelines: list[list[dict]], now: datetime) -> bool:
    return now - latest_agent_activity(timelines) >= STALL_AFTER


def sweep_claim(timeline: list[dict]) -> datetime | None:
    """When the sweep last claimed the item (WORKING_LABEL): a claim by anyone else, such as a
    session acting as alice-bot, starts no new count of its interruptions."""
    return max((parse_time(event["created_at"]) for event in timeline
                if event["event"] == "labeled" and event["label"]["name"] == WORKING_LABEL
                and event["actor"]["login"] == SWEEP_ACTOR), default=None)


def interruption_marks(timeline: list[dict]) -> list[datetime]:
    """When her session marked the item's round interrupted (INTERRUPTED_LABEL) since the sweep's
    latest claim, oldest first: a mark from an earlier round does not count, nor one on an item
    the sweep never claimed."""
    claimed = sweep_claim(timeline)
    if claimed is None:
        return []
    return sorted(
        parse_time(event["created_at"]) for event in timeline
        if event["event"] == "labeled" and event["label"]["name"] == INTERRUPTED_LABEL
        and event["actor"]["login"] == AGENT_LOGIN and parse_time(event["created_at"]) >= claimed
    )


def sweep_tries(timeline: list[dict], marks: list[datetime]) -> list[datetime]:
    """When the sweep tried the round since the first of these marks: its own changes of
    INTERRUPTED_LABEL."""
    return [
        parse_time(event["created_at"]) for event in timeline
        if event["event"] in {"labeled", "unlabeled"}
        and event["label"]["name"] == INTERRUPTED_LABEL
        and event["actor"]["login"] == SWEEP_ACTOR and parse_time(event["created_at"]) >= marks[0]
    ]


def claimed_session(timeline: list[dict]) -> str | None:
    """The session of the newest round recorded on the item since the sweep's claim."""
    claimed = sweep_claim(timeline)
    sessions = [round_.session for round_ in rounds_in(timeline) if round_.at >= claimed]
    return sessions[-1] if sessions else None


def continue_interrupted(  # pylint: disable=too-many-arguments,too-many-locals
    item: dict,
    timelines: list[list[dict]],
    marks: list[datetime],
    github: "GitHub",
    send: Callable[[str, str], int],
    now: datetime,
    dry_run: bool,
    log: Callable[[str], None],
) -> str:
    """Report a round her session's StopFailure hook marked interrupted and, an hour after the
    latest mark or try, ask the session the item's record names for the sweep's claim to carry
    on. The mark comes off before the message, so a session that fails again at once is marked
    anew; a refused message puts it back for the next try, unless the session is gone. Returns
    "held" while the round holds its slot, "refused" when it holds it after a refused message,
    "lost" when it holds it but its mark could not be put back, and "stalled" when it is marked
    stalled instead (see MAX_INTERRUPTIONS); all but "held" fail the run. Tries are
    hourly for HOURLY_TRIES_FOR from the first mark since her last sign of work, then twice a
    day."""
    number, kind, closed = item["number"], kind_of(item), item["state"] == "closed"
    timeline = timelines[0]
    interruptions, first = len(marks), marks[0]
    worked = max((at for at in her_signs(timelines) if at < marks[-1]), default=None)
    marks = [mark for mark in marks if worked is None or mark > worked]
    claimed = sweep_claim(timeline)
    session = claimed_session(timeline)
    stopped = ("Alice's session stopped on an API error (a usage limit, an overload or a cut-off"
               " answer)")
    # A person's stop, or a request since the claim: an answer round keeps older ones (D43).
    effective = effective_labels({label["name"] for label in item["labels"]}, timeline)
    asked = sorted(label for label in effective & ({SKIP_LABEL} | REQUEST_LABELS)
                   if label == SKIP_LABEL or any(
                       event["event"] == "labeled" and event["label"]["name"] == label
                       and parse_time(event["created_at"]) >= claimed for event in timeline))
    if (interruptions > MAX_INTERRUPTIONS or now - first >= MAX_INTERRUPTED_FOR or asked
            or session is None):
        if asked:
            # Stalled, the item takes a person's request the usual way (D36).
            cause = f"{stopped} and a person set {', '.join(asked)} meanwhile"
        elif session is None:
            cause = f"{stopped} and the sweep has no session recorded to ask to carry on"
        else:
            cause = (f"{stopped} {interruptions} times since the sweep started this round, the"
                     f" first {(now - first).days} days ago")
        log(f"::error::#{number} stalled: {cause}")
        if not dry_run:
            github.remove_label(number, INTERRUPTED_LABEL)
            mark_stalled(number, kind, github, closed=closed, cause=cause)
        return "stalled"
    minutes = int((now - marks[-1]).total_seconds() // 60)
    # A stop in the last hour fails the run, the notice a person sees; an older one waits quietly.
    level = "::error::" if now - marks[-1] < RETRY_INTERRUPTED_AFTER else "::warning::"
    log(f"{level}#{number} {stopped} {minutes} minutes ago ({INTERRUPTED_LABEL}); the sweep asks"
        f" it to carry on hourly for {HOURLY_TRIES_FOR.seconds // 3600} hours, then twice a day")
    # The hourly phase ends with the try due at its end, then tries are twice a day.
    # A try in the hourly phase is followed by another an hour after it or the stop it met.
    tries = sweep_tries(timeline, marks)
    attempted = max(tries, default=marks[0])
    wait = (RETRY_INTERRUPTED_AFTER if attempted - marks[0] < HOURLY_TRIES_FOR
            else RETRY_LATER_AFTER)
    if dry_run or now - max(tries + [marks[-1]]) < wait:
        return "held"
    github.remove_label(number, INTERRUPTED_LABEL)
    try:
        send(session, CONTINUE_TEXT)
    except SessionUnreachable as error:
        if error.gone:
            cause = f"{stopped} and the session it ran in is gone, so it cannot carry on"
            log(f"::error::#{number} stalled: {cause}: {error}")
            mark_stalled(number, kind, github, closed=closed, cause=cause)
            return "stalled"
        log(f"::error::#{number} her session did not take the request to carry on, so it stays"
            f" {INTERRUPTED_LABEL} for the next try: {error}")
        try:
            github.add_labels(number, [INTERRUPTED_LABEL])
        except RuntimeError as label_error:
            log(f"::error::#{number} lost its {INTERRUPTED_LABEL} mark: {label_error}")
            return "lost"
        return "refused"
    except SendUnconfirmed as error:
        # The message may have arrived, so the mark stays off: a new stop marks it again, and
        # silence stalls it after 24 hours.
        log(f"::warning::#{number} her session may not have received the request to carry on:"
            f" {error}")
        return "held"
    log(f"#{number} asked her session {session} to carry on")
    return "held"


def start_limit(running: int) -> int:
    return max(0, min(MAX_STARTS_PER_SWEEP, MAX_RUNNING - running))


def kind_of(item: dict) -> str:
    return "pull request" if "pull_request" in item else "issue"


def dispatch(
    decision: Decision,
    github: "GitHub",
    fire: Callable[[str, set[int]], tuple[str, int]],
    send: Callable[[str, str], int],
    log: Callable[[str], None] = print,
    *,
    exhausted: set[int],
) -> str:
    """Claim the item, send its round into the issue's session or start a new one on an account
    not in `exhausted`, and record the round, with the account its session runs on, in the item's
    description (rounds.py), which notifies nobody. Returns the session URL.

    The label goes on first: neither /fire nor a send has an idempotency key, so the label is the
    duplicate guard. An unreachable session leaves the round to a new one, which the start text
    tells about it. A 4xx from /fire means no session started, so the claim is undone and
    FireRefused propagates; a 5xx, timeout or lost answer from either may hide a delivered round,
    so the claim stays, the round is recorded and FireUnconfirmed propagates after a comment
    tells people what to do.
    """
    number = decision.number
    removed = [label for label in CLAIM_REMOVES if label in decision.current_labels]
    # The sweep's mark that this merge had no person's approval: the timeline names who set it.
    github.add_labels(number, [WORKING_LABEL] + (
        [SELF_MERGE_LABEL] if decision.self_merge else []))
    for label in removed:
        github.remove_label(number, label)
    kind = {
        "merge": decision.approval is not None,
        "conflict": decision.conflict_head,
        "validates": decision.validation.pull_request if decision.validation else None,
        "answer": decision.answer,
    }
    session_url, account = None, None
    try:
        if decision.session:
            try:
                account = send(decision.session, decision.resume_text)
                session_url = decision.session
            except SessionUnreachable as error:
                log(f"::warning::#{number} her session {decision.session} is unreachable, so a new"
                    f" one starts: {error}")
                decision.earlier_session = decision.session
        if session_url is None:
            session_url, account = fire(decision.fire_text, exhausted)
    except FireRefused:
        if removed:
            github.add_labels(number, removed)
        github.remove_label(number, WORKING_LABEL)
        if decision.self_merge:
            github.remove_label(number, SELF_MERGE_LABEL)
        raise
    except FireUnconfirmed as error:
        # The record marks the round as dispatched, so its requests are taken up: they are
        # marked too, as a mention sent without confirmation into a running session is. A send
        # names its session, which the next round tries again; a start names none.
        if isinstance(error, SendUnconfirmed):
            outcome = f"may not have received this round: sending it into {decision.session}"
            session, account = decision.session, decision.session_account
        else:
            outcome = "may not have started: the start request"
            session, account = None, None
        if decision.validation:
            mark_validated(decision, github, log)
        github.record_round(number, session, account=account, **kind)
        closed_round = decision.validation or decision.answer
        github.comment(
            number,
            f"Alice's session {outcome} got no confirmation ({error}). This {decision.kind} keeps"
            f" `{WORKING_LABEL}` so no second session starts. If Alice posts nothing within 24"
            f" hours, the sweep marks it `{STALLED_LABEL}`; adding `{CONTINUE_LABEL}`"
            f"{' to the issue, reopened if closed,' if closed_round else ''}"
            " then starts"
            " her again.",
        )
        react_on_requests(decision, github, log)
        raise
    # Before the record: should it fail, the label still keeps the round from starting again.
    if decision.validation:
        mark_validated(decision, github, log)
    github.record_round(number, session_url, account=account, **kind)
    react_on_requests(decision, github, log)
    return session_url


def mark_validated(decision: Decision, github: "GitHub", log: Callable[[str], None]) -> None:
    """Label the merged PR so later sweeps skip it without reading its issue. Only a speed-up:
    the issue's round record already holds it, so a failure only warns. Alice can add the
    label too, which spares only her own check."""
    pull_request = decision.validation.pull_request
    try:
        github.add_labels(pull_request, [VALIDATED_LABEL])
    except RuntimeError as error:
        log(f"::warning::#{pull_request} could not be labeled {VALIDATED_LABEL}: {error}")


def react_on_requests(decision: Decision, github: "GitHub", log: Callable[[str], None]) -> None:
    """Show each person whose request the round took up that it reached her. Called only after
    the round is recorded: a 🚀 on a mention newer than the latest round reads as sent into her
    session, so reacting first would drop the request when the record fails. A failure only
    warns: the round has started, or may have."""
    for comment_id in decision.request_comment_ids:
        try:
            github.react(comment_id)
        except RuntimeError as error:
            log(f"::warning::#{decision.number} could not react on request comment {comment_id}:"
                f" {error}")


def delivered_mentions(timeline: list[dict], github: "GitHub") -> set[int]:
    """The mentions since her latest start that the sweep sent into a running session. Raises
    RuntimeError when the reactions cannot be read: the item then waits, since counting the
    mentions either way could start a duplicate round or drop someone's request."""
    return {
        event["id"] for event in person_mentions(timeline) if github.reacted(event["id"])
    }


def deliver_mentions(
    items: list[tuple[int, list[dict]]],
    session: str | None,
    github: "GitHub",
    send: Callable[[str, str], None],
    now: datetime,
    dry_run: bool,
    log: Callable[[str], None],
) -> None:
    """Send each person's @mention made while her session runs into that session, once: the
    sweep's reaction on the comment records the delivery, and shows the person it reached her. A
    send that got no confirmation may have arrived, so it is marked too, as dispatch does."""
    for number, timeline in items:
        try:
            delivered = delivered_mentions(timeline, github)
        except RuntimeError as error:
            log(f"::warning::#{number} mentions wait: their reactions are unreadable: {error}")
            continue
        for mention in person_mentions(timeline, delivered):
            login = mention["actor"]["login"]
            # Like a round, it waits until the person has had time to finish writing.
            if now - parse_time(mention["updated_at"]) < QUIET_PERIOD:
                continue
            if session is None:
                log(f"::warning::#{number} {login}'s mention waits: her running session is unknown")
                continue
            if dry_run:
                log(f"#{number} would send {login}'s mention into {session}")
                continue
            text = (
                f"New request from the sweep: {login} mentioned you on #{number} while this"
                f" session runs: {mention['html_url']}\n\nRead it with"
                f" `python3 scripts/alice/issue_text.py {number}` and take it into this run (alice"
                " skill, Requests during a run)."
            )
            try:
                send(session, text)
            except SessionUnreachable as error:
                log(f"::warning::#{number} {login}'s mention not sent into {session}: {error}")
                continue
            except FireUnconfirmed as error:
                log(f"::warning::#{number} {login}'s mention may not have reached {session}:"
                    f" {error}")
            try:
                github.react(mention["id"])
            except RuntimeError as error:
                log(f"::warning::#{number} could not mark {login}'s mention as sent: {error}")
                continue
            log(f"#{number} sent {login}'s mention into {session}")


def is_her_commit(event: dict) -> bool:
    """A commit of hers, or GitHub's "Update branch" merge. GitHub also commits what a person
    edits in the web UI, a suggestion committed from a review included, with the person as the
    author."""
    if event["committer"]["email"] == AGENT_EMAIL:
        return True
    return event["committer"]["email"] == GITHUB_COMMITTER_EMAIL and (
        len(event["parents"]) > 1 or event["author"]["email"] == AGENT_EMAIL)


def conflicting_head_or_none(
    github: "GitHub", number: int, log: Callable[[str], None]
) -> str | None:
    """The PR's conflicting head, or None when GitHub would not answer: an unread mergeability
    costs the PR this sweep's conflict round, never its review or merge round."""
    try:
        return github.conflicting_head(number)
    except RuntimeError as error:
        log(f"::warning::#{number} pull request: its mergeability is unreadable: {error}")
        return None


def mark_stalled(number: int, kind: str, github: "GitHub", closed: bool = False,
                 cause: str = "Alice has neither commented nor pushed for 24 hours") -> None:
    github.add_labels(number, [STALLED_LABEL])
    github.remove_label(number, WORKING_LABEL)
    # A stalled round holds a closed item until a person reopens it and asks.
    request = (
        "Reopening the issue and adding" if closed else "Adding"
    ) + f" `{CONTINUE_LABEL}` sends her a round in that session"
    github.comment(
        number,
        f"{cause}, so this {kind} is marked"
        f" `{STALLED_LABEL}` and her running slot is freed. Her session may still be running."
        f" {request}; `{RESTART_LABEL}` starts her over in a new one.",
    )


def reviewers_of(
    issue: dict, timeline: list[dict], github: "GitHub",
    pull_request_timelines: dict[int, list[dict]],
) -> set[str]:
    """Who reviews her work on the issue (D24), with the reviewers added by review requests on
    her PRs that declare it, whose timelines it reads into `pull_request_timelines`. Raises
    RuntimeError when GitHub would not answer."""
    declaring = agent_pull_requests_declaring(timeline, issue["number"])
    for pr in declaring:
        if pr not in pull_request_timelines:
            pull_request_timelines[pr] = github.timeline(pr)
    return with_requested_reviewers(
        issue_reviewers(issue, timeline, github.is_developer),
        [(named_at, pull_request_timelines[pr]) for pr, named_at in declaring.items()],
        github.is_developer)


def unfinished_stall(timeline: list[dict]) -> tuple[Round, datetime] | None:
    """The sweep's latest round on the item, with when the sweep marked it stalled, when Alice has
    not handed it over since, before the mark or after it: a stall mark leaves a session that may
    still run (Dragons, "A stalled session may still run"), and one that added alice-done did not
    stall. A label the sweep restored after a refused start is no mark."""
    rounds = rounds_in(timeline)
    if not rounds:
        return None
    latest = max(rounds, key=lambda round_: round_.at)
    since = latest.at
    # Only the round's own label history: a claim's removal before the start must not pair with
    # a later stall mark as a restoration.
    added = [event for event in drop_restorations(
        [event for event in timeline if event["event"] in ("labeled", "unlabeled")
         and parse_time(event["created_at"]) > since])
        if event["event"] == "labeled"]
    marks = [parse_time(event["created_at"]) for event in added
             if event["label"]["name"] == STALLED_LABEL and event["actor"]["login"] == SWEEP_ACTOR]
    finished = any(event["label"]["name"] == DONE_LABEL and event["actor"]["login"] == AGENT_LOGIN
                   for event in added)
    return (latest, max(marks)) if marks and not finished else None


def continue_validation(
    decision: Decision, timeline: list[dict], github: "GitHub",
    pull_request_timelines: dict[int, list[dict]], log: Callable[[str], None],
) -> None:
    """A person's request on an issue whose latest round was a validation that stalled (the
    sweep marked it, an unconfirmed start included, and she did not hand it over) continues that
    validation, in a new session on a restart: an Issue run would find the fix merged, and the
    sweep schedules no second validation of a PR unless `alice-validated` is taken off it. A
    validation that finished leaves the request to the issue's round. A failed read holds the
    issue until a later sweep: an Issue round would take the request and drop the validation
    for good."""
    # The effective labels keep alice-stalled from any earlier stall of the issue, so the round's
    # own history decides.
    stall = unfinished_stall(timeline)
    latest = stall[0] if stall else None
    if not latest or latest.validates is None:
        return
    number = latest.validates
    try:
        merged_at = parse_time(github.issue(number)["pull_request"]["merged_at"])
        deploy = github.production_deploy_containing(github.merge_commit(number), merged_at)
        if number not in pull_request_timelines:
            pull_request_timelines[number] = github.timeline(number)
    except RuntimeError as error:
        log(f"::warning::#{decision.number} issue waits: its validation of #{number} is"
            f" unreadable: {error}")
        decision.picked = False
        decision.reason = f"its stalled validation of #{number} is unreadable"
        return
    if deploy is None:
        return
    # The continuation is recorded as a round of its own, like any validation round.
    rounds = sum(round_.validates == number for round_ in rounds_in(timeline)) + 1
    decision.validation = Validation(number, *deploy, continued=True,
                                     last_round=rounds >= MAX_VALIDATION_ROUNDS)
    decision.reason += f"; continues the validation of #{number}"
    name_sessions(decision, [timeline, pull_request_timelines[number]])


def validation_decision(
    pull_request: dict, github: "GitHub", now: datetime, running_pull_requests: Collection[int],
    pull_request_timelines: dict[int, list[dict]],
) -> Decision:
    """The validation round a merged PR of hers gets, at Risk 4 of 4 or when its Risk section
    asks for one, with its reviewers and session, or why not yet (D47). The API calls come
    after the checks that need none: before its validation is due counted from the merge, no
    deploy could have made it due. Raises RuntimeError when GitHub or the deployment tool would
    not answer, and the PR waits for the next sweep."""
    number = pull_request["number"]
    current = {label["name"] for label in pull_request["labels"]}

    def skip(reason: str) -> Decision:
        return Decision(number, "pull request", False, f"validation: {reason}")

    if SKIP_LABEL in current:
        return skip(f"{SKIP_LABEL} is set")
    soak, source = validate_after(pull_request["body"])
    if soak is None:
        return skip("its Risk section rules out a check after its release")
    merged_at = parse_time(pull_request["pull_request"]["merged_at"])
    if now < merged_at + soak:
        return skip(f"merged on {merged_at.date().isoformat()}; due {soak.days} days after its"
                    " production deploy")
    declared = linked_issues(pull_request["body"])
    if not declared:
        return skip("its description declares no issue")
    deploy = github.production_deploy_containing(github.merge_commit(number), merged_at)
    if deploy is None:
        return skip("no production deploy ships it yet")
    validation = Validation(number, *deploy)
    due = validation.deployed_at + soak
    if now < due:
        return skip(f"deployed in {validation.deploy}; due at {due.isoformat()}"
                    f" ({soak.days} days, {source})")
    # Only a person's removal lifts a skip-alice (D22), which only the label's history shows.
    if number not in pull_request_timelines:
        pull_request_timelines[number] = github.timeline(number)
    if SKIP_LABEL in effective_labels(current, pull_request_timelines[number]):
        return skip(f"{SKIP_LABEL} still counts: only a bot or {AGENT_LOGIN} removed it")
    # The issue she was given: a PR may also declare an epic or another person's issue.
    issue = next((issue for issue in map(github.issue, declared)
                  if AGENT_LOGIN in {user["login"] for user in issue["assignees"]}), None)
    if issue is None:
        return skip(f"no issue it declares is assigned to {AGENT_LOGIN}")
    issue_number = issue["number"]
    issue_timeline = github.timeline(issue_number)
    # Taking `alice-validated` off the PR asks for another round: she does when production was
    # not ready for the step the PR left her, and a person may.
    removals = [parse_time(event["created_at"]) for event in pull_request_timelines[number]
                if event["event"] == "unlabeled" and event["label"]["name"] == VALIDATED_LABEL]
    decision = evaluate_validation(pull_request, issue, issue_timeline, validation, now,
                                   running_pull_requests, max(removals, default=None))
    if decision.picked:
        # Reads the timelines of her PRs that declare the issue, which name the session too.
        decision.reviewers = reviewers_of(issue, issue_timeline, github, pull_request_timelines)
        name_sessions(decision, [issue_timeline] + [
            pull_request_timelines[pr]
            for pr in agent_pull_requests_declaring(issue_timeline, issue_number)])
    return decision


def read_timelines(github: "GitHub", numbers: Iterable[int]) -> dict[int, list[dict]]:
    """The timelines of `numbers`, read PARALLEL_READS at a time. One GitHub would not answer for
    is left out: the step that needs it reads it again and handles the failure as its own."""
    def read(number: int) -> list[dict] | None:
        try:
            return github.timeline(number)
        except RuntimeError:
            return None
    numbers = list(dict.fromkeys(numbers))
    with ThreadPoolExecutor(PARALLEL_READS) as pool:
        timelines = pool.map(read, numbers)
    return {number: timeline for number, timeline in zip(numbers, timelines)
            if timeline is not None}


def sweep(
    github: "GitHub",
    fire: Callable[[str, set[int]], tuple[str, int]],
    send: Callable[[str, str], int],
    now: datetime,
    dry_run: bool,
    log: Callable[[str], None] = print,
    self_merge_mode: str = "off",
    self_merge_max_risk: int = judy.DEFAULT_MAX_RISK,
    *,
    accounts: list[int],
) -> int:
    """Run one sweep; returns the process exit code. `self_merge_mode` is `off`, `shadow`
    (record the pull requests she would merge herself, merge none) or `on`, where she merges
    the ones at or under `self_merge_max_risk` (1 to 4). `accounts` are Alice's accounts that
    take rounds: one whose session holds an interrupted round takes none until it resumes."""
    running = 0
    # Rounds her session's StopFailure hook marked interrupted in the last hour, or stalled for it
    # this sweep: they fail the run, the notice a person sees.
    interrupted: list[int] = []
    # The rounds still held, with their session, whose account is most likely at its usage limit.
    held_sessions: dict[int, str | None] = {}
    # The sessions her running rounds hold, so an answer round never goes into a busy one.
    running_sessions: set[str] = set()
    pull_requests_of_running_issues: set[int] = set()
    running_pull_requests: set[int] = set()
    assigned_issues = github.open_issues_assigned_to_agent()
    assigned_numbers = {issue["number"] for issue in assigned_issues}
    # Her closed issues a person @mentioned her on lately, for answer rounds: one comment listing
    # keeps the sweep from reading every closed issue a label or bot touched.
    closed_unreadable = False
    try:
        mentioned = github.issues_mentioning_agent(now - ANSWER_WINDOW)
        closed_issues = [
            issue for issue in github.closed_issues_assigned_to_agent(now - ANSWER_WINDOW)
            if issue["number"] in mentioned
        ] if mentioned else []
    except RuntimeError as error:
        log(f"::warning::closed issues skipped this sweep, and validations wait: {error}")
        closed_issues, closed_unreadable = [], True
    her_issue_numbers = assigned_numbers | {issue["number"] for issue in closed_issues}
    # A validation round claims an issue that may be closed (D47), so closed items count too.
    # No round runs on a closed PR; a merge round that ended before removing its label leaves
    # one behind, which holds no session.
    working = [
        item for item in github.items_labeled(WORKING_LABEL)
        if not (kind_of(item) == "pull request" and item["state"] == "closed")
    ]
    read = read_timelines(github, (item["number"] for item in working))

    def timeline_of(number: int) -> list[dict]:
        if number not in read:
            read[number] = github.timeline(number)
        return read[number]

    def agent_pull_requests_of(number: int) -> list[int]:
        return [
            pr for pr, author in referencing_pull_requests(timeline_of(number), number).items()
            if author == AGENT_LOGIN
        ]

    read |= read_timelines(github, (
        related for item in working if item["number"] in read
        for related in (
            agent_pull_requests_of(item["number"]) if kind_of(item) == "issue"
            else [issue for issue in linked_issues(item["body"]) if issue in her_issue_numbers]
        ) if related not in read
    ))
    for item in working:
        number, kind = item["number"], kind_of(item)
        timeline = timeline_of(number)
        timelines = [timeline]
        if kind == "issue":
            agent_pull_requests = agent_pull_requests_of(number)
            timelines += [timeline_of(pr) for pr in agent_pull_requests]
        current = {label["name"] for label in item["labels"]}
        marks = interruption_marks(timeline) if INTERRUPTED_LABEL in current else []
        if INTERRUPTED_LABEL in current and not marks:
            log(f"#{number} {INTERRUPTED_LABEL} is left from an earlier round")
            if not dry_run:
                github.remove_label(number, INTERRUPTED_LABEL)
        if marks:
            # A fresh stop, a lost mark or a stall fails the run; a held round pauses the rest.
            outcome = continue_interrupted(item, timelines, marks, github, send, now, dry_run,
                                           log)
            if outcome != "held" or now - marks[-1] < RETRY_INTERRUPTED_AFTER:
                interrupted.append(number)
            if outcome == "stalled":
                continue
            held_sessions[number] = claimed_session(timeline)
        if marks or not is_stalled(timelines, now):
            running += 1
            if kind == "issue":
                pull_requests_of_running_issues.update(agent_pull_requests)
                items = [(number, timeline)] + list(zip(agent_pull_requests, timelines[1:]))
            else:
                running_pull_requests.add(number)
                # A round on her PR runs in its issue's session, so mentions on that issue, closed
                # or open, reach it too; an issue the PR names that is not hers (an epic, say) is
                # left alone.
                items = [(number, timeline)] + [
                    (issue, timeline_of(issue)) for issue in linked_issues(item["body"])
                    if issue in her_issue_numbers
                ]
            log(f"#{number} running")
            session = latest_session(timelines)
            if session:
                running_sessions.add(session)
            # Into a session stopped at its limit, a mention waits in its conversation for the
            # turn that carries on; holding it back could outlast a closed issue's mention window.
            deliver_mentions(items, session, github, send, now, dry_run, log)
            continue
        log(f"#{number} stalled: no comment or push from {AGENT_LOGIN} for 24 hours")
        if not dry_run:
            mark_stalled(number, kind, github, closed=item["state"] == "closed")

    # The held rounds' sessions may be named with their account on the item or on the issue or
    # PRs it goes with, read above or below.
    working_timelines = list(read.values())
    # Read again after the loop above, which marks stalled items.
    read = read_timelines(github, assigned_numbers)
    issues = [(issue, timeline_of(issue["number"])) for issue in assigned_issues]
    pull_requests_of_issue = {
        issue["number"]: agent_pull_requests_of(issue["number"]) for issue in assigned_issues
    }
    # A PR whose issue is no longer Alice's has no reviewer whose approval she merges on. An
    # issue whose reviewer could not be read starts nothing this sweep: telling her "none"
    # would make her request nobody, and no merge round beats a wrong one.
    reviewers_of_issue = {}
    unknown_reviewers = set()
    open_pull_requests = github.open_pull_requests_by_agent()
    pull_request_timelines = read_timelines(github, [
        *(pr for issue, timeline in issues
          for pr in agent_pull_requests_declaring(timeline, issue["number"])),
        *(pr["number"] for pr in open_pull_requests),
    ])
    for issue, timeline in issues:
        try:
            reviewers_of_issue[issue["number"]] = reviewers_of(
                issue, timeline, github, pull_request_timelines)
        except RuntimeError as error:
            log(f"::warning::#{issue['number']} reviewer unknown, so it waits: {error}")
            reviewers_of_issue[issue["number"]] = set()
            unknown_reviewers.add(issue["number"])
    reviewers_of_pull_request = {
        pr: reviewers_of_issue[number]
        for number, prs in pull_requests_of_issue.items() for pr in prs
    }
    issue_timelines = {issue["number"]: timeline for issue, timeline in issues}
    issue_items = {issue["number"]: issue for issue, _ in issues}
    issue_of_pull_request = {
        pr: issue for issue, prs in pull_requests_of_issue.items() for pr in prs
    }
    # Every issue of hers a pull request addresses: each can keep it from a self-merge.
    issues_of_pull_request: dict[int, list[int]] = {}
    for issue, prs in sorted(pull_requests_of_issue.items()):
        for pr in prs:
            issues_of_pull_request.setdefault(pr, []).append(issue)
    # A conflict round needs nobody to ask, so it goes only where her assignment counts and a
    # person's skip-alice on the issue holds it too.
    levelable_issues = {
        issue["number"] for issue, timeline in issues
        if agent_assignment_counts(timeline)[0] and SKIP_LABEL not in effective_labels(
            {label["name"] for label in issue["labels"]}, timeline)
    }
    levelable = {pr for issue in levelable_issues for pr in pull_requests_of_issue[issue]}

    def kept_by_issue(issue: int) -> str | None:
        """Why one of a pull request's issues keeps it for a person; None when it does not."""
        # Her run on the issue must have handed over, with someone to read the notice: a
        # stalled run's PR is unfinished work, which only a person's request resumes (D36).
        # The labels as they are now: the sweep's claim takes both off when a run resumes.
        issue_labels = {label["name"] for label in issue_items[issue]["labels"]}
        if DONE_LABEL not in issue_labels or STALLED_LABEL in issue_labels:
            return f"her run on issue #{issue} has not handed over"
        if not reviewers_of_issue.get(issue):
            return f"issue #{issue} has no reviewer to tell"
        if (judy.HOLD_LABEL in effective_labels(issue_labels, issue_timelines[issue])
                or judy.asks_to_hold(issue_items[issue].get("body"), issue_timelines[issue])):
            return f"issue #{issue} asks to hold it ({judy.HOLD_LABEL})"
        # A person's word on the issue since her last round there is theirs to have answered.
        started = latest_dispatch(issue_timelines[issue]) or EPOCH
        if any(event["event"] == "commented" and judy.is_person(event["actor"])
               and parse_time(event["created_at"]) > started
               for event in issue_timelines[issue]):
            return f"a person commented on issue #{issue} since her run"
        return None

    def self_merge_commit(pull_request: dict) -> str | None:
        """The head of a pull request she may merge herself now, by Judy's rules (judy.py). One
        she is to merge first gets the sweep's notice, and merges once it has been quiet for
        the hold after that. In shadow mode, and above the risk limit, both steps go to the
        issue's hidden record instead, so what its reviewer then does can be compared with
        the verdict without having been shaped by it."""
        number = pull_request["number"]
        # A person's skip-alice on any one of its issues, or an assignment that does not
        # count there, keeps it from her.
        if (self_merge_mode == "off" or number not in levelable
                or not levelable_issues.issuperset(issues_of_pull_request[number])):
            return None
        # Every issue of hers the pull request addresses must agree; the findings go to the
        # first one's record.
        for linked in issues_of_pull_request[number]:
            kept = kept_by_issue(linked)
            if kept:
                log(f"#{number} no self-merge: {kept}")
                return None
        issue = issues_of_pull_request[number][0]
        timeline = pull_request_timelines[number]
        current = {label["name"] for label in pull_request["labels"]}
        try:
            facts = github.self_merge_facts(
                number, timeline, effective_labels(current, timeline))
        except RuntimeError as error:
            # The PR keeps its other rounds: only the self-merge waits for a readable sweep.
            log(f"::warning::#{number} no self-merge: its facts are unreadable: {error}")
            return None
        would = judy.verdict(facts, None)
        if not would.go:
            log(f"#{number} no self-merge: {'; '.join(would.blockers)}")
            return None
        allowed = judy.verdict(facts, self_merge_max_risk)
        if self_merge_mode != "on" or not allowed.go:
            why = "; ".join(allowed.blockers) or "shadow mode merges nothing"
            log(f"#{number} would self-merge {would.commit[:10]} (Risk {would.level}): {why}")
            # The two steps of a self-merge, written to the issue's hidden record instead of
            # the pull request, so that what its reviewer does is not shaped by the verdict.
            found = {finding.kind: finding for finding in findings_in(issue_timelines[issue])
                     if (finding.pull_request, finding.commit) == (number, would.commit)}
            if "notice" not in found:
                step = "notice"
            elif "would-merge" not in found and now >= max(
                    would.ready_at, found["notice"].at + judy.HOLD):
                step = "would-merge"
            else:
                return None
            if not dry_run:
                try:
                    github.record_finding(issue, step, number, would.commit)
                except RuntimeError as error:
                    # The PR keeps its other rounds; the next sweep records the finding.
                    log(f"::warning::#{number} finding not recorded on #{issue}: {error}")
            return None
        if not judy.noticed(timeline, SWEEP_ACTOR, would.commit):
            log(f"#{number} self-merges after its hold: its notice goes out first")
            if not dry_run:
                try:
                    github.comment(number, judy.notice(facts))
                except RuntimeError as error:
                    # The PR keeps its other rounds; the next sweep posts the notice.
                    log(f"::warning::#{number} notice not posted: {error}")
            return None
        if now < would.ready_at:
            log(f"#{number} self-merges once quiet until {would.ready_at:%H:%M} UTC")
            return None
        return would.commit

    decisions = []
    for pr in open_pull_requests:
        try:
            if pr["number"] not in pull_request_timelines:
                pull_request_timelines[pr["number"]] = github.timeline(pr["number"])
            decisions.append(evaluate_review_round(
                pr, pull_request_timelines[pr["number"]], now,
                issue_session_running=pr["number"] in pull_requests_of_running_issues,
                reviewers=reviewers_of_pull_request.get(pr["number"], ()),
                head_at=lambda at, n=pr["number"]: github.head_at(n, at),
                delivered=delivered_mentions(pull_request_timelines[pr["number"]], github),
                # Only a PR whose issue she still holds: one she was taken off is nobody's to level.
                conflicting_head=(lambda n=pr["number"]: conflicting_head_or_none(github, n, log))
                if pr["number"] in levelable else lambda: None,
                self_merge_commit=lambda pull_request=pr: self_merge_commit(pull_request),
            ))
        except RuntimeError as error:
            # One PR GitHub would not answer for must not stop the sweep for every other item.
            log(f"::warning::#{pr['number']} pull request skipped: {error}")
    # Open issues whose own round could not be decided this sweep: a validation on one waits,
    # since that round might have been picked and its claim would drop a person's request.
    unevaluated_issues = set()
    linked_work_unreadable = False
    for issue, timeline in issues:
        try:
            delivered = delivered_mentions(timeline, github)
        except RuntimeError as error:
            log(f"::warning::#{issue['number']} issue skipped: its mention reactions are"
                f" unreadable: {error}")
            unevaluated_issues.add(issue["number"])
            continue

        # Its linked-work lookup is the only GitHub call evaluate_issue makes.
        try:
            decisions.append(evaluate_issue(
                issue, timeline,
                lambda i=issue, t=timeline: github.work_by_others(i["number"], t), now,
                running_pull_requests=running_pull_requests, delivered=delivered,
            ))
        except RuntimeError as error:
            # One issue GitHub would not answer for must not stop the sweep for every other item;
            # the run still fails at its end, so a lookup that keeps failing shows red. A failed
            # GraphQL call's message repeats the query before gh's answer, so its last line is kept.
            log(f"::warning::#{issue['number']} issue waits: its linked work is unreadable:"
                f" {str(error).strip().splitlines()[-1].strip()}")
            unevaluated_issues.add(issue["number"])
            linked_work_unreadable = True
    working_numbers = {item["number"] for item in working}
    answer_pull_requests: dict[int, set[int]] = {}
    read |= read_timelines(github, (
        issue["number"] for issue in closed_issues
        if issue["number"] not in working_numbers and issue["number"] not in read))
    for issue in closed_issues:
        number = issue["number"]
        if number in working_numbers:
            continue
        try:
            timeline = timeline_of(number)
            # Her merged PR's rounds are the newest, so it is read with her open ones.
            declaring = list(agent_pull_requests_declaring(timeline, number))
            pull_request_timelines_of_issue = [timeline_of(pr) for pr in declaring]
            decision = evaluate_closed_issue(
                issue, timeline, now, delivered=delivered_mentions(timeline, github),
                running_pull_requests=running_pull_requests,
                pull_request_timelines=pull_request_timelines_of_issue)
            if decision.picked:
                answer_pull_requests[number] = set(declaring)
                name_sessions(decision, [timeline] + pull_request_timelines_of_issue)
        except RuntimeError as error:
            log(f"::warning::#{number} closed issue skipped: {error}")
            unevaluated_issues.add(number)
            linked_work_unreadable = True
            continue
        decisions.append(decision)
    for decision in decisions:
        if decision.kind == "issue" and decision.picked and not decision.answer:
            continue_validation(decision, issue_timelines[decision.number], github,
                                pull_request_timelines, log)
    try:
        merged = github.merged_pull_requests_by_agent(
            max(VALIDATIONS_FROM, now - VALIDATION_WINDOW))
    except RuntimeError as error:
        # The lowest-priority rounds must not hold the others back.
        log(f"::warning::validations skipped this sweep: {error}")
        merged = []
    for pull_request in merged:
        try:
            decision = validation_decision(
                pull_request, github, now, running_pull_requests, pull_request_timelines)
        except RuntimeError as error:
            log(f"::warning::#{pull_request['number']} validation skipped: {error}")
            continue
        # Its claim would remove a person's request label, and its round hide their
        # mention, so the issue's own round, which takes them up, goes first.
        if decision.picked and closed_unreadable:
            decision = Decision(decision.number, "issue", False,
                                f"{decision.reason}: waits until closed issues can be read")
        elif decision.picked and decision.number in unevaluated_issues:
            decision = Decision(decision.number, "issue", False,
                                f"{decision.reason}: waits until its issue's own round is decided")
        elif decision.picked and any(
                other.number == decision.number and other.picked
                for other in decisions if other.kind == "issue"):
            decision = Decision(decision.number, "issue", False,
                                f"{decision.reason}: waits for the issue's own round")
        if decision.picked:
            reviewers_of_issue.setdefault(decision.number, decision.reviewers)
        decisions.append(decision)
    for decision in decisions:
        if not decision.picked:
            log(f"#{decision.number} {decision.kind} skipped: {decision.reason}")

    picks = sorted((d for d in decisions if d.picked), key=lambda d: d.sort_key)
    limit = start_limit(running)
    log(f"{running} running; up to {limit} new sessions this sweep")
    # Rounds sort before issues, so an issue whose PR got a round in this sweep is seen after it.
    started: set[int] = set()
    sessions_sent: set[str] = set()
    closed_round_sessions: set[str] = set()
    held = False
    position = 0
    # An account whose session holds an interrupted round takes no start and no round into its
    # sessions; a round whose account the record does not name stands for one such account. With
    # every account on held, everything waits.
    owners = session_accounts([*working_timelines, *read.values(),
                               *pull_request_timelines.values()])
    held_on = {number: owners.get(session) for number, session in held_sessions.items()}
    exhausted = {account for account in held_on.values() if account is not None}
    unnamed = sum(account is None for account in held_on.values())
    every_account_held = bool(held_on) and len(set(accounts) - exhausted) <= unnamed
    for decision in picks:
        if every_account_held:
            log(f"#{decision.number} {decision.kind} waits: Alice's round on"
                f" #{', #'.join(map(str, held_on))} stopped, most likely at her accounts' usage"
                " limits")
            continue
        issue = decision.number if decision.kind == "issue" else (
            issue_of_pull_request.get(decision.number))
        if issue in unknown_reviewers:
            log(f"#{decision.number} {decision.kind} waits: its reviewer could not be read")
            held = True
            continue
        if decision.conflict_head and issue in started:
            log(f"#{decision.number} pull request waits: a session on its issue starts this sweep")
            continue
        if decision.kind == "issue" and decision.number in started:
            log(f"#{decision.number} issue waits: another session on it starts this sweep")
            continue
        if decision.kind == "issue" and started & set(
                pull_requests_of_issue.get(decision.number, ())
                or answer_pull_requests.get(decision.number, ())):
            log(f"#{decision.number} issue waits: a round on her pull request starts this sweep")
            continue
        # A validation or answer round names its session itself: its issue may be closed, and the
        # merge round's record, the newest, is on the merged PR.
        if not decision.restart and not decision.validation and not decision.answer:
            timelines = [pull_request_timelines[decision.number]] if issue is None else (
                [issue_timelines[issue]] + [
                    pull_request_timelines[pr] for pr in pull_requests_of_issue[issue]
                    if pr in pull_request_timelines
                ])
            decision.session = latest_session(timelines)
            decision.session_account = session_accounts(timelines).get(decision.session)
        # A round never goes into a session a running round holds, the closed issues' rounds
        # included, which the guards above, reading her open issues, do not see.
        if decision.session and decision.session in running_sessions:
            log(f"#{decision.number} {decision.kind} waits: a running round holds its session")
            continue
        account = decision.session_account
        if account in exhausted:
            stopped = [number for number, owner in held_on.items() if owner == account]
            log(f"#{decision.number} {decision.kind} waits: its session runs on account"
                f" {account}, whose round on #{', #'.join(map(str, stopped))} stopped, most likely"
                " at its usage limit")
            continue
        # The guards above read her open issues, so a round on a closed issue (a validation or an
        # answer) and another round can still share a session: the later one waits.
        closed_round = decision.validation or decision.answer
        if decision.session and decision.session in (
                sessions_sent if closed_round else closed_round_sessions):
            log(f"#{decision.number} {decision.kind} waits: another round goes into its session"
                " this sweep")
            continue
        position += 1
        if position > limit:
            log(f"#{decision.number} {decision.kind} waits for a free slot: {decision.reason}")
            continue
        started.add(decision.number)
        decision.reviewers = reviewers_of_issue.get(issue, ())
        if decision.session:
            sessions_sent.add(decision.session)
            if closed_round:
                closed_round_sessions.add(decision.session)
        if dry_run:
            into = f"; into {decision.session}" if decision.session else ""
            reviewers = ", ".join(sorted(decision.reviewers)) or "none"
            log(f"#{decision.number} {decision.kind} would start: {decision.reason}{into};"
                f" reviewers {reviewers}")
            continue
        try:
            session_url = dispatch(decision, github, fire, send, log, exhausted=exhausted)
        except FireRefused as error:
            # Its claim is undone, so a later sweep starts it once a routine takes starts again.
            log(f"::error::Every routine refused to start #{decision.number}, so it waits for a"
                f" later sweep; a 429 is a routine's or account's limit: {error}")
            return 1
        except FireUnconfirmed as error:
            # No more starts, but the run still ends red below if it held work.
            log(f"::warning::#{decision.number} start unconfirmed, no more starts: {error}")
            break
        log(f"#{decision.number} {decision.kind} started: {decision.reason}; {session_url}")
    # Held work fails the run, so a lookup that keeps failing shows as a red run instead of work
    # that silently never starts: a held start, validations held while closed issues cannot be
    # listed, or an issue with her PR, whose approval cannot start a merge round without a
    # reviewer. An issue that would start nothing does not.
    return 1 if (held or linked_work_unreadable or closed_unreadable or interrupted
                 or any(pull_requests_of_issue[n] for n in unknown_reviewers)) else 0


class Routines:  # pylint: disable=too-few-public-methods
    """Alice's routines, one per Claude account, taking starts in turn so her sessions
    spread over the accounts' usage limits.

    A refused start moves on to the next routine: a refusal means no session started, so another
    routine cannot duplicate one. An unconfirmed start may have created a session and is never
    retried. A refusal other than 429, the hourly limit's answer (and, inferred, a usage limit's),
    needs a person, such as a revoked token or a paused routine, so it is kept in `attention`,
    which fails the sweep run even when another routine took the start.
    """

    def __init__(self, fires: list[tuple[int, Callable[[str], str]]], first: int, log=print):
        # (account number, fire) pairs: the accounts that are off are left out (main).
        self.fires = fires
        self.next = first % len(fires)
        self.log = log
        self.attention: list[str] = []
        self.reported: set[int] = set()
        # Accounts that answered 429 this sweep: a limit lifts by itself, yet is worth a red run.
        self.limited: set[int] = set()

    def __call__(self, text: str, skip: set[int]) -> tuple[str, int]:
        """Start a session on the next account not in `skip`; returns it and that account."""
        refusal = None
        for attempt in range(len(self.fires)):
            index = (self.next + attempt) % len(self.fires)
            account, fire = self.fires[index]
            if account in skip:
                continue
            try:
                session_url = fire(text)
            except FireRefused as error:
                self.log(f"::warning::Routine {account} refused the start: {error}")
                # One entry per routine: each answer's text differs by its request id.
                if error.status == 429:
                    self.limited.add(account)
                elif account not in self.reported:
                    self.reported.add(account)
                    self.attention.append(f"Routine {account} refused a start: {error}")
                refusal = error
                continue
            self.next = index + 1
            return session_url, account
        raise refusal


def fire_routine(url: str, token: str, text: str) -> str:
    """POST the routine's /fire endpoint and return the new session's URL.

    https://platform.claude.com/docs/en/api/claude-code/routines-fire
    """
    request = urllib.request.Request(
        url,
        data=json.dumps({"text": text}).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "experimental-cc-routine-2026-04-01",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=FIRE_TIMEOUT_SECONDS) as response:
            body = json.load(response)
    except urllib.error.HTTPError as error:
        detail = f"HTTP {error.code}: {error.read().decode(errors='replace')[:500]}"
        if 400 <= error.code < 500:
            raise FireRefused(detail, error.code) from error
        raise FireUnconfirmed(detail) from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise FireUnconfirmed(f"no answer: {error}") from error
    if "claude_code_session_url" not in body:
        raise FireUnconfirmed(f"answer without a session URL: {json.dumps(body)[:500]}")
    return body["claude_code_session_url"]


class SignInFailed(Exception):
    """An account could not be signed in to claude.ai this sweep. `needs_person` marks a cause
    that every later sweep meets until a person acts (no stored sign-in, one claude.ai refused,
    or a sweep credential the secret store rejects), as opposed to one the next sweep may not
    meet (no Claude CLI or secret-store credentials on the runner, a claude.ai outage)."""

    def __init__(self, detail: str, needs_person: bool = False, sweep_key: bool = False):
        super().__init__(detail)
        self.needs_person = needs_person
        # The sweep's own secret-store credential, not the account, is at fault: one problem for
        # every account.
        self.sweep_key = sweep_key


class Sessions:  # pylint: disable=too-few-public-methods
    """Sends rounds into Alice's existing cloud sessions (D38), as `send(session_url, text)`.

    Only a claude.ai sign-in of the account that owns a session can send into it (`claude -p
    --cloud`); /fire tokens cannot. Each account is signed in at most once per sweep from the
    refresh token in its LOGIN_SECRET. A sign-in replaces that token and the old one stops
    working, so the new one is stored back before anything uses it; if storing fails, the account
    stays signed out after this sweep until a person runs scripts/alice/sign-in-claude.sh again.
    Every account is tried until one delivers, since the others answer that they cannot reach
    the session. An account that needs a person to sign it in again,
    now or within LOGIN_RENEWAL_LEAD_TIME, is kept in `attention`, which fails the sweep run.
    `off` lists the accounts a person turned off, which are not tried.
    """

    def __init__(self, accounts: list[int], off: Collection[int] = (), log=print,
                 run=subprocess.run):
        self.accounts = accounts
        self.off = off
        self.log = log
        self.run = run
        self.attention: list[str] = []
        self.sweep_key_reported = False
        # None once an account's sign-in failed this sweep, so it is not tried again.
        self.config_dirs: dict[int, str | None] = {}

    def __call__(self, session_url: str, text: str) -> int:
        """Send `text` into the session; returns the account that delivered it."""
        failures = [f"account {account} is turned off" for account in sorted(self.off)]
        # A session no account finds may belong to one turned off, so it is not known to be gone.
        gone = not self.off
        for account in self.accounts:
            config_dir = self._signed_in(account)
            if config_dir is None:
                failures.append(f"account {account} is not signed in")
                gone = False
                continue
            error = self._send(config_dir, session_url, text)
            if error is None:
                return account
            failures.append(f"account {account}: {error}")
            # An account that does not own the session answers "not found"; its owner answers
            # "archived" once it is, which settles it whatever the other accounts say.
            if re.search("archived", error, re.IGNORECASE):
                raise SessionUnreachable("; ".join(failures), gone=True)
            gone = gone and bool(re.search("not found", error, re.IGNORECASE))
        raise SessionUnreachable("; ".join(failures), gone=gone)

    def _signed_in(self, account: int) -> str | None:
        if account not in self.config_dirs:
            try:
                self.config_dirs[account] = self._sign_in(account)
            # Anything a sign-in raises leaves the round to a new session; the item is claimed.
            except Exception as error:  # pylint: disable=broad-exception-caught
                self.log(f"::warning::Alice's account {account} could not sign in to claude.ai, so"
                         f" her rounds start new sessions ({error!r}). A sign-in that got as far"
                         f" as claude.ai may have spent the stored token; if this repeats, a person"
                         f" runs scripts/alice/sign-in-claude.sh {account}.")
                # pylint: disable=no-member  # narrowed by the isinstance checks
                if isinstance(error, SignInFailed) and error.sweep_key:
                    problem = ("The secret store refused the sweep's access: replace"
                               " ALICE_SWEEP_SECRETS_ACCESS, or restore its grant on"
                               f" alice-sweep/claude-login-* ({error})")
                    if not self.sweep_key_reported:
                        self.sweep_key_reported = True
                        self.attention.append(problem)
                elif isinstance(error, SignInFailed) and error.needs_person:
                    self.attention.append(f"Alice's account {account} could not sign in to"
                                          f" claude.ai: {error}")
                # pylint: enable=no-member
                self.config_dirs[account] = None
        return self.config_dirs[account]

    def _secret(self, *args: str, value: str | None = None) -> str:
        result = self.run(
            [SECRETS_CLI, *args], input=value, capture_output=True, text=True,
            check=False, timeout=CLAUDE_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            answer = result.stderr.lower()
            needs_person = any(text in answer for text in SECRETS_NEED_PERSON)
            raise SignInFailed(
                f"{SECRETS_CLI} {args[0]}: {result.stderr.strip()[:300]}",
                needs_person=needs_person,
                sweep_key=needs_person and SECRET_NOT_FOUND not in answer,
            )
        return result.stdout

    def _sign_in(self, account: int) -> str:
        secret_id = LOGIN_SECRET.format(account=account)
        try:
            stored = json.loads(self._secret("get", secret_id))
            self.log(f"::add-mask::{stored['refresh_token']}")
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError) as error:
            raise SignInFailed(f"{secret_id}: {error!r}") from error
        config_dir = tempfile.mkdtemp(prefix=f"claude-login-{account}-")
        environment = os.environ | {
            "CLAUDE_CONFIG_DIR": config_dir,
            "CLAUDE_CODE_OAUTH_REFRESH_TOKEN": stored["refresh_token"],
            "CLAUDE_CODE_OAUTH_SCOPES": stored["scopes"],
        }
        try:
            result = self.run(
                [CLAUDE_CLI, "auth", "login"], env=environment, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, check=False, timeout=CLAUDE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SignInFailed(f"claude auth login: {error}") from error
        if result.returncode != 0:
            output = (result.stdout + result.stderr).strip()
            # A 4xx but 429 is claude.ai refusing the stored token ("Login failed: Request failed
            # with status code 400" on stderr for a stale one); others may pass.
            raise SignInFailed(f"claude auth login: {output[:300]}",
                               needs_person=bool(re.search(r"status code 4(?!29)\d\d", output)))
        try:
            with open(os.path.join(config_dir, ".credentials.json"), encoding="utf-8") as file:
                oauth = json.load(file)["claudeAiOauth"]
            self.log(f"::add-mask::{oauth['refreshToken']}")
        except (OSError, ValueError, KeyError) as error:
            # The sign-in already spent the stored token, so the account stays signed out.
            raise SignInFailed(f"the sign-in stored no credentials: {error!r}",
                               needs_person=True) from error
        try:
            self._secret(
                "put", secret_id,
                value=json.dumps({"refresh_token": oauth["refreshToken"],
                                  "scopes": stored["scopes"]}),
            )
        except (OSError, subprocess.TimeoutExpired, SignInFailed) as error:
            self.log(f"::warning::Alice's account {account} signed in, but its new token could not"
                     f" be stored ({error}). After this sweep it stays signed out until a person"
                     f" runs scripts/alice/sign-in-claude.sh {account}.")
            self.attention.append(f"Alice's account {account} lost its stored sign-in.")
        ends = datetime.fromtimestamp(oauth["refreshTokenExpiresAt"] / 1000, timezone.utc)
        if ends - datetime.now(timezone.utc) < LOGIN_RENEWAL_LEAD_TIME:
            self.log(f"::warning::Alice's account {account} signs out on {ends:%Y-%m-%d %H:%M} UTC;"
                     f" renew it with scripts/alice/sign-in-claude.sh {account}.")
            self.attention.append(f"Alice's account {account} signs out on"
                                  f" {ends:%Y-%m-%d %H:%M} UTC.")
        return config_dir

    def _send(self, config_dir: str, session_url: str, text: str) -> str | None:
        """None once the session took the message, else the reason it did not. What the CLI
        printed goes to the log only, since SendUnconfirmed's text is posted on the item."""
        try:
            result = self.run(
                [CLAUDE_CLI, "-p", text, "--cloud", session_url, "--output-format", "json"],
                env=os.environ | {"CLAUDE_CONFIG_DIR": config_dir}, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, check=False, timeout=CLAUDE_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as error:
            raise SendUnconfirmed("claude -p --cloud did not answer in time") from error
        except OSError as error:
            return f"claude -p --cloud could not run: {error}"
        for line in result.stdout.splitlines():
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            if isinstance(answer, dict) and "ok" in answer:
                return None if answer["ok"] else str(answer.get("error"))
        self.log(f"::warning::claude -p --cloud exited {result.returncode} without an answer:"
                 f" {(result.stdout + result.stderr).strip()[:500]}")
        raise SendUnconfirmed("claude -p --cloud gave no answer")


class GitHub:  # pylint: disable=too-many-public-methods
    """The repository through `gh api`, authenticated by GH_TOKEN, and by `reaction_token`, a
    token of alice-bot's, for the delivery reaction."""

    def __init__(self, repository: str, reaction_token: str = ""):
        self.repository = repository
        self.reaction_token = reaction_token
        # Problems the sweep worked around that a person must fix, as Routines.attention.
        self.attention: list[str] = []
        self.developers: dict[str, bool] = {}
        # Each base branch's head, read once per sweep.
        self.branch_heads: dict[str, str] = {}

    def _api(self, *args: str, payload: dict | None = None, token: str = "") -> Any:
        """`gh api` with `args`, and `payload` as the request's JSON body on stdin: a description
        passed as an argument can exceed the system's argument size limit. `token` replaces
        GH_TOKEN for this call."""
        if payload is not None:
            args = (*args, "--input", "-")
        result = subprocess.run(["gh", "api", *args], capture_output=True, text=True, check=False,
                                input=None if payload is None else json.dumps(payload),
                                env=os.environ | {"GH_TOKEN": token} if token else None)
        if result.returncode != 0:
            raise RuntimeError(f"gh api {' '.join(args)} failed: {result.stderr.strip()}")
        return json.loads(result.stdout) if result.stdout.strip() else None

    @staticmethod
    def _retried(call: Callable[[], Any]) -> Any:
        """`call`, tried RECORD_ATTEMPTS times."""
        for _ in range(RECORD_ATTEMPTS - 1):
            try:
                return call()
            except RuntimeError as error:
                # Only GitHub's answer: a history read's arguments hold a whole GraphQL query.
                answer = str(error).rsplit(" failed: ", 1)[-1].replace("\n", " ")
                print(f"::warning::a GitHub call failed, retrying in"
                      f" {RECORD_RETRY_SECONDS} s: {answer}")
                time.sleep(RECORD_RETRY_SECONDS)
        return call()

    def _paginated(self, path: str) -> list[dict]:
        pages = self._api("--paginate", "--slurp", path)
        return [item for page in pages for item in page]

    def items_labeled(self, label: str) -> list[dict]:
        """Open and closed issues and PRs that carry the label now."""
        return self._paginated(
            f"repos/{self.repository}/issues"
            f"?labels={urllib.parse.quote(label)}&state=all&per_page=100"
        )

    def merged_pull_requests_by_agent(self, since: datetime) -> list[dict]:
        """Her PRs merged since then that declare Risk 4 of 4, or whose Risk section asks for
        her check after their release at a lower level, and whose validation round the sweep
        has not labeled as started (D47)."""
        stamp = since.isoformat().replace("+00:00", "Z")
        items = self._paginated(
            f"repos/{self.repository}/issues"
            f"?creator={AGENT_LOGIN}&state=closed&since={stamp}&per_page=100"
        )
        return [
            item for item in items
            if "pull_request" in item and item["pull_request"]["merged_at"]
            and parse_time(item["pull_request"]["merged_at"]) >= since
            and VALIDATED_LABEL not in {label["name"] for label in item["labels"]}
            and (declared_level(item["body"]).level == "High"
                 or asks_validation(item["body"]))
        ]

    def self_merge_facts(self, number: int, timeline: list[dict],
                         labels: set[str]) -> judy.Facts:
        """What the self-merge rules read of a pull request, with the sweep's own reading of
        its timeline and of the labels a person set."""
        return judy.read_facts(self.repository, number, timeline, labels)

    def issue(self, number: int) -> dict:
        return self._api(f"repos/{self.repository}/issues/{number}")

    def merge_commit(self, number: int) -> str:
        return self._api(f"repos/{self.repository}/pulls/{number}")["merge_commit_sha"]

    @functools.cached_property
    def production_deploys(self) -> list[tuple[str, datetime]] | RuntimeError:
        """The commit and finish time of each of the latest successful production deploys, oldest
        first. A published release is not a deploy: it can wait unapproved, or be deployed by
        hand later. Read once per sweep, a failure included, so a hung read costs one timeout,
        not one per PR waiting on it."""
        # Every failure becomes a RuntimeError, the one the validation rounds catch: anything
        # else would end the whole sweep, every other round included.
        try:
            result = subprocess.run(
                [DEPLOYS_CLI, "list-production", "--limit", "100"],
                capture_output=True, text=True, check=False, timeout=CLAUDE_TIMEOUT_SECONDS,
            )
            if result.returncode != 0:
                return RuntimeError(f"{DEPLOYS_CLI} list-production failed:"
                                    f" {result.stderr.strip()[:300]}")
            # UTC keeps due times comparable, whatever offset the tool prints.
            return sorted(
                ((deploy["commit"], parse_time(deploy["finished_at"]).astimezone(timezone.utc))
                 for deploy in json.loads(result.stdout)),
                key=lambda deploy: deploy[1])
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as error:
            failure = RuntimeError(f"{DEPLOYS_CLI} list-production failed: {error}")
            failure.__cause__ = error
            return failure

    def production_deploy_containing(self, commit: str,
                                     merged_at: datetime) -> tuple[str, datetime] | None:
        """The short commit and finish time of the first production deploy whose commit holds
        this one. Its commit, not its date, decides: a deploy can carry a head locked before the
        merge."""
        deploys = self.production_deploys
        if isinstance(deploys, RuntimeError):
            raise RuntimeError(str(deploys)) from deploys
        for deployed, deployed_at in deploys:
            if deployed_at < merged_at:
                continue
            path = f"repos/{self.repository}/compare/{commit}...{deployed}"
            if self._api(path)["status"] in ("ahead", "identical"):
                return deployed[:10], deployed_at
        return None

    def open_issues_assigned_to_agent(self) -> list[dict]:
        items = self._paginated(
            f"repos/{self.repository}/issues?assignee={AGENT_LOGIN}&state=open&per_page=100"
        )
        return [item for item in items if "pull_request" not in item]

    def issues_mentioning_agent(self, since: datetime) -> set[int]:
        """The issues and PRs a person's comment created since `since` @mentions her on."""
        stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        comments = self._paginated(
            f"repos/{self.repository}/issues/comments?since={stamp}&per_page=100")
        return {
            int(comment["issue_url"].rsplit("/", 1)[1]) for comment in comments
            # A deleted author's comment may have no user (unverified), as issue_text.py allows.
            if comment["user"] and is_person(comment["user"])
            and MENTION.search(comment["body"] or "")
            and parse_time(comment["created_at"]) >= since
        }

    def closed_issues_assigned_to_agent(self, since: datetime) -> list[dict]:
        """Her closed issues updated since `since`, which a new comment does."""
        stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        items = self._paginated(
            f"repos/{self.repository}/issues?assignee={AGENT_LOGIN}&state=closed"
            f"&since={stamp}&per_page=100"
        )
        return [item for item in items if "pull_request" not in item]

    def open_pull_requests_by_agent(self) -> list[dict]:
        items = self._paginated(
            f"repos/{self.repository}/issues?creator={AGENT_LOGIN}&state=open&per_page=100"
        )
        return [item for item in items if "pull_request" in item]

    def conflicting_head(self, number: int) -> tuple[str, str] | None:
        """The head of a ready PR GitHub reports as unmergeable into its base, with the base
        branch's head, else None: a draft is still her session's, and while GitHub computes it
        (None) the next sweep reads again."""
        pull = self._api(f"repos/{self.repository}/pulls/{number}")
        # Only master, which she cannot push, keeps her own push from re-arming a round (D22).
        if pull["mergeable"] is not False or pull["draft"] or pull["base"]["ref"] != "master":
            return None
        base = pull["base"]["ref"]
        if base not in self.branch_heads:
            self.branch_heads[base] = self._api(
                f"repos/{self.repository}/git/ref/heads/{base}")["object"]["sha"]
        return pull["head"]["sha"], self.branch_heads[base]

    def is_developer(self, login: str) -> bool:
        """Admin on the repository, the permission the developers' group holds: the workflow's
        token cannot read org groups but reads a collaborator's permission; a failed read holds
        the issue's starts and rounds for that sweep."""
        if login not in self.developers:
            path = f"repos/{self.repository}/collaborators/{login}/permission"
            self.developers[login] = self._api(path)["permission"] == "admin"
        return self.developers[login]

    def timeline(self, number: int) -> list[dict]:
        """The item's timeline, with a ROUND_EVENT entry for each round its record lists, and
        `edited_only_by_author` on each edited comment of a person that mentions her since her
        latest start. Its cross-references keep only issues and PRs of this repository: another
        repository's PR shares numbers with ours, and one with no source names none."""
        events = [
            event for event in self._paginated(
                f"repos/{self.repository}/issues/{number}/timeline?per_page=100")
            if event["event"] != "cross-referenced" or (
                (source := event["source"]["issue"])
                and source["repository"]["full_name"] == self.repository)
        ]
        # Every round starts with the sweep's claim, so the edit history of an item it never
        # claimed holds no record and is not read.
        if any(event["event"] == "labeled" and event["label"]["name"] == WORKING_LABEL
               and event["actor"]["login"] == SWEEP_ACTOR for event in events):
            events += [
                {"event": FINDING_EVENT, "finding": entry} if isinstance(entry, Finding)
                else {"event": ROUND_EVENT, "round": entry} for entry in self.record(number)]
        since = latest_dispatch(events) or EPOCH
        for event in events:
            if (event["event"] == "commented" and event["updated_at"] != event["created_at"]
                    and is_person(event["actor"]) and parse_time(event["created_at"]) > since
                    and MENTION.search(event["body"])):
                event["edited_only_by_author"] = self.edited_only_by_author(event)
        return events

    def edited_only_by_author(self, comment: dict) -> bool:
        """Whether the comment's edit history names its author for every edit. A deleted
        revision, an editor GitHub no longer names, a history longer than the page read or one
        GitHub returns empty or not at all could hide someone else's edit, so each reads as
        not, and the mention waits as an edited one without this check would."""
        try:
            edits = self._retried(lambda: self._api(
                "graphql", "-f", f"query={COMMENT_EDITORS_QUERY}",
                "-f", f"id={comment['node_id']}",
            ))["data"]["node"]["userContentEdits"]
        except RuntimeError as error:
            answer = str(error).rsplit(" failed: ", 1)[-1].replace("\n", " ")
            print(f"::warning::{comment['actor']['login']}'s edited mention waits: its edit"
                  f" history is unreadable: {answer}")
            return False
        return bool(edits["nodes"]) and not edits["pageInfo"]["hasNextPage"] and all(
            edit["deletedAt"] is None and edit["editor"]
            and edit["editor"]["login"] == comment["actor"]["login"]
            for edit in edits["nodes"])

    def record(self, number: int) -> list[Round | Finding]:
        """The item's trusted record (rounds.py), oldest first."""
        def api(*args: str) -> Any:
            return self._retried(lambda: self._api(*args))
        return history_record(edits_page(api, self.repository, number))

    def _add_to_record(self, number: int, entry: Round | Finding) -> None:
        """Add an entry to the item's record. Each attempt reads the description right before
        writing it, so it keeps the edits saved before that read; one saved between the read
        and the write is lost, as GitHub has no conditional update of a description."""
        entries = self.record(number) + [entry]
        path = f"repos/{self.repository}/issues/{number}"

        def write() -> None:
            body = with_record(self._api(path)["body"], entries)
            self._api("-X", "PATCH", path, payload={"body": body})
        self._retried(write)

    def record_round(  # pylint: disable=too-many-arguments
            self, number: int, session: str | None, merge: bool = False,
            conflict: tuple[str, str] | None = None, validates: int | None = None,
            answer: bool = False, account: int | None = None) -> None:
        """Add a round, started now, to the item's record. A session link the record cannot
        hold is recorded as unconfirmed, as a start that names none is."""
        if session and not SESSION_URL.fullmatch(session):
            print(f"::warning::#{number} records its round as unconfirmed: {session!r} is not a"
                  " session link the record can hold")
            session = None
        self._add_to_record(number, Round(
            datetime.now(timezone.utc).replace(microsecond=0), session, merge, conflict,
            validates, answer, account))

    def record_finding(self, issue: int, kind: str, pull_request: int, commit: str) -> None:
        """Add what Judy found now for a commit of the issue's pull request to the issue's
        record."""
        self._add_to_record(issue, Finding(
            datetime.now(timezone.utc).replace(microsecond=0), kind, pull_request, commit))

    def head_at(self, number: int, at: datetime) -> str | None:
        """The commit the PR's branch pointed to at `at`, from the repository's push history,
        newest first; a commit's own date says nothing about when it was pushed."""
        branch = self._api(f"repos/{self.repository}/pulls/{number}")["head"]["ref"]
        pushes = self._paginated(
            f"repos/{self.repository}/activity"
            f"?ref={urllib.parse.quote(f'refs/heads/{branch}', safe='')}&per_page=100"
        )
        return next((push["after"] for push in pushes if parse_time(push["timestamp"]) <= at),
                    None)

    def work_by_others(self, number: int, timeline: list[dict]) -> list[str]:
        """Branches and open pull requests that address the issue and are not alice-bot's. A PR
        addresses it when GitHub links it as closing the issue or its description names it
        with "Part of #N" or a closing keyword (AGENTS.md); one that only mentions it
        does not."""
        owner, repo = self.repository.split("/")
        linked = self._api(
            "graphql", "-f", f"query={LINKED_WORK_QUERY}",
            "-f", f"owner={owner}", "-f", f"repo={repo}", "-F", f"number={number}",
        )["data"]["repository"]["issue"]
        # GitHub sends a null ref for a linked branch since deleted.
        branches = [
            node["ref"]["name"] for node in linked["linkedBranches"]["nodes"] if node["ref"]
        ]
        # Branches an issue-branch bot creates as issue-<n>-<slug> are not linked.
        branches += [
            ref["ref"].removeprefix("refs/heads/") for ref in self._api(
                f"repos/{self.repository}/git/matching-refs/heads/issue-{number}-"
            )
        ]
        pull_requests = referencing_pull_requests(timeline, number)
        for node in linked["closedByPullRequestsReferences"]["nodes"]:
            # A deleted account's PR has a null author.
            author = node["author"]
            pull_requests[node["number"]] = author["login"] if author else "a deleted account"
        return [f"branch {name}" for name in branches] + [
            f"pull request #{pr} by {author}"
            for pr, author in sorted(pull_requests.items())
            if author != AGENT_LOGIN
        ]

    def add_labels(self, number: int, labels: list[str]) -> None:
        fields = [arg for label in labels for arg in ("-f", f"labels[]={label}")]
        self._api("-X", "POST", f"repos/{self.repository}/issues/{number}/labels", *fields)

    def remove_label(self, number: int, label: str) -> None:
        path = f"repos/{self.repository}/issues/{number}/labels/{urllib.parse.quote(label)}"
        self._api("-X", "DELETE", path)

    def comment(self, number: int, body: str) -> None:
        self._api(
            "-X", "POST", f"repos/{self.repository}/issues/{number}/comments", "-f", f"body={body}"
        )

    def reacted(self, comment_id: int) -> bool:
        reactions = self._paginated(
            f"repos/{self.repository}/issues/comments/{comment_id}/reactions")
        # The workflow's login adds it when alice-bot's token is unusable.
        return any(
            reaction["user"]["login"] in (AGENT_LOGIN, SWEEP_ACTOR)
            and reaction["content"] == DELIVERED_REACTION
            for reaction in reactions
        )

    @staticmethod
    def _refused(error: RuntimeError) -> bool:
        """Whether GitHub refused the token itself: a 404 is how a private repository answers a
        token that cannot see it, and a 403 also answers a rate limit, which passes."""
        answer = str(error)
        return (any(f"(HTTP {status})" in answer for status in (401, 403, 404))
                and "rate limit" not in answer.lower())

    def _drop_reaction_token(self, problem: str) -> None:
        """React as the workflow's login for the rest of the run, and fail the run on `problem`."""
        self.reaction_token = ""
        self.attention.append(f"{problem}; the sweep reacts as the workflow's login instead")

    def check_reaction_token(self) -> None:
        """Keep alice-bot's token only when it signs in as her and sees the repository: another
        login's rocket marks no delivery, so every mention would be sent again on each sweep."""
        if not self.reaction_token:
            self._drop_reaction_token("ALICE_REACTION_TOKEN is not set")
            return
        try:
            login = self._api("user", token=self.reaction_token)["login"]
        except RuntimeError as error:
            if self._refused(error):
                self._drop_reaction_token(f"ALICE_REACTION_TOKEN is refused: {error}")
                return
            # Unchecked, it could be another login's: this run reacts as the workflow's.
            self.reaction_token = ""
            print(f"::warning::ALICE_REACTION_TOKEN could not be checked, so this run reacts as"
                  f" the workflow's login: {error}")
            return
        if login != AGENT_LOGIN:
            self._drop_reaction_token(
                f"ALICE_REACTION_TOKEN signs in as {login}, not {AGENT_LOGIN}")
            return
        try:
            self._api(f"repos/{self.repository}", token=self.reaction_token)
        except RuntimeError as error:
            # Another failure keeps it: her login is checked, and react falls back on a refusal.
            if self._refused(error):
                self._drop_reaction_token(f"ALICE_REACTION_TOKEN is refused: {error}")
                return
            answer = str(error).replace("\n", " ")
            print(f"::warning::ALICE_REACTION_TOKEN could not read {self.repository}: {answer}")

    def react(self, comment_id: int) -> None:
        """The rocket as alice-bot, else as the workflow's login, which marks the delivery too.
        Her token is dropped for the run only when GitHub refused it and took the workflow's."""
        request = ("-X", "POST", f"repos/{self.repository}/issues/comments/{comment_id}/reactions",
                   "-f", f"content={DELIVERED_REACTION}")
        refusal = None
        if self.reaction_token:
            try:
                self._api(*request, token=self.reaction_token)
                return
            except RuntimeError as error:
                refusal = error if self._refused(error) else None
                answer = str(error).replace("\n", " ")
                print(f"::warning::the rocket on comment {comment_id} failed as {AGENT_LOGIN},"
                      f" retrying as the workflow's login: {answer}")
        self._api(*request)
        if refusal:
            self._drop_reaction_token(f"ALICE_REACTION_TOKEN failed to react ({refusal})")


def self_merge_policy(mode: str, limit: str) -> dict:
    """The sweep's self-merge settings from the two repository variables. Unset, the mode is
    the trial's, which merges nothing. A typo must neither stop the sweep nor widen what she
    merges: an unknown mode is off, and a limit that is set but is not 1 to 4 becomes the
    strictest."""
    mode, limit = mode.strip().lower() or judy.DEFAULT_MODE, limit.strip()
    if mode not in judy.MODES:
        print(f"::warning::ALICE_SELF_MERGE is {mode!r}, not one of {', '.join(judy.MODES)}:"
              " using off")
    if limit and limit not in ("1", "2", "3", "4"):
        print(f"::warning::ALICE_SELF_MERGE_MAX_RISK is {limit!r}, not 1 to 4: using 1")
        limit = "1"
    return {
        "self_merge_mode": mode if mode in judy.MODES else "off",
        "self_merge_max_risk": int(limit) if limit else judy.DEFAULT_MAX_RISK,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print decisions, write nothing")
    parser.add_argument(
        "--repo", default=os.environ.get("GITHUB_REPOSITORY", "example-org/monorepo"),
        help="owner/name of the repository",
    )
    args = parser.parse_args()

    now = datetime.now(timezone.utc)
    policy = self_merge_policy(os.environ.get("ALICE_SELF_MERGE", ""),
                               os.environ.get("ALICE_SELF_MERGE_MAX_RISK", ""))
    # ALICE_ROUTINE_FIRE_URL and ALICE_ROUTINE_TOKEN, then _2, _3... for each further account.
    routines = [
        (os.environ[name], os.environ[name.replace("FIRE_URL", "TOKEN")])
        for name in sorted(os.environ)
        if name.startswith("ALICE_ROUTINE_FIRE_URL") and os.environ[name]
    ]
    # Account n owns routine n and signs in from alice-sweep/claude-login-<n>. An account a person
    # turned off keeps its secrets but gets no start and no sign-in, so its refusals do not fail
    # every sweep that reaches it. Checked in a dry run too, which a person runs to try a change.
    try:
        off = accounts_off(os.environ.get("ALICE_ACCOUNTS_OFF", ""), len(routines))
    except ValueError as error:
        print(f"::error::ALICE_ACCOUNTS_OFF: {error}")
        return 1
    if args.dry_run:
        return sweep(GitHub(args.repo), refuse_to_fire, refuse_to_send, now, dry_run=True,
                     accounts=[account for account in range(1, len(routines) + 1)
                               if account not in off], **policy)
    if not routines or not all(token for _, token in routines):
        print("::error::Each ALICE_ROUTINE_FIRE_URL* needs its ALICE_ROUTINE_TOKEN*")
        return 1
    on = [(account, url, token) for account, (url, token) in enumerate(routines, 1)
          if account not in off]
    if off:
        print(f"::notice::Alice's accounts {', '.join(map(str, sorted(off)))} are off"
              f" (ALICE_ACCOUNTS_OFF): the sweep starts no session on them and signs none in")
    # The ten-minute slot picks the first routine, so consecutive sweeps start on different
    # accounts.
    fire = Routines(
        [(account, functools.partial(fire_routine, url, token)) for account, url, token in on],
        first=int(now.timestamp() // 600),
    )
    send = Sessions([account for account, _, _ in on], off=off)
    github = GitHub(args.repo, os.environ.get("ALICE_REACTION_TOKEN", ""))
    try:
        github.check_reaction_token()
        result = sweep(github, fire, send, now, dry_run=False,
                       accounts=[account for account, _, _ in on], **policy)
    finally:
        # The sweep carried on around these, so they would otherwise show only as warnings in a
        # green run: a red run is what a person notices.
        for problem in fire.attention + send.attention + github.attention:
            print(f"::error::{problem.rstrip('.')}. A person fixes it, as"
                  " routines/alice/README.md says.")
        for account in sorted(fire.limited):
            print(f"::error::Routine {account} is at a limit (429), so the other accounts took its"
                  " starts; it takes starts again once the limit lifts")
    return 1 if fire.attention or fire.limited or send.attention or github.attention else result


def accounts_off(value: str, accounts: int) -> set[int]:
    """The account numbers ALICE_ACCOUNTS_OFF lists, comma-separated, such as "2,3"; a blank
    value turns none off, and at least one account must stay on."""
    if not value.strip():
        return set()
    off = set()
    for entry in (entry.strip() for entry in value.split(",")):
        if not entry.isdigit() or not 1 <= int(entry) <= accounts:
            raise ValueError(f"{entry!r} is not an account number from 1 to {accounts}")
        off.add(int(entry))
    if accounts and len(off) == accounts:
        raise ValueError("every account is off, so no session could start")
    return off


def refuse_to_fire(text: str, _skip: set[int]) -> tuple[str, int]:
    raise AssertionError(f"a dry run never fires ({text})")


def refuse_to_send(session_url: str, text: str) -> int:
    raise AssertionError(f"a dry run never sends ({session_url}: {text})")


if __name__ == "__main__":
    sys.exit(main())
