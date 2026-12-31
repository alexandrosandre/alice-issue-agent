#!/usr/bin/env python3
"""Judy: whether Alice may merge one of her pull requests herself, with no person's
approval.

Named after the judge in cryptography's cast of Alice and Bob. The sweep asks her for a ready
pull request of Alice's that no person has touched (sweep.py), so the answer comes from master's
copy of this file and from what GitHub reports, never from Alice's session. Every rule must
hold; a pull request that fails one waits for its reviewer's approval.

The rules, all checked by code (D54 in `docs/design.md` has the reasons). The first three read
what GitHub reports, and bound the others, which read what her session wrote:
- nobody has acted on it: no person, and no bot other than the known automations, reviewed,
  commented or pushed, and no person asked to keep it (`alice-block-automerge`);
- it changes nothing in a protected area (PROTECTED_PATHS): her own pipeline, skills and CI,
  the reviewer of her pull requests, the project's deployment, database table definitions and
  access rules, authentication;
- it has no conflict with master, its CI ran on its head commit, every check there is green
  (the preview deployment aside) and Bob's review of that commit finished; an open thread of
  Bob's holds nothing, since her review and merge rounds have their own rules for those, and
  a person's is that person acting;
- every step its description lists before the merge is ticked as done, and a workflow change
  it hands over, which she may not push, is in that list;
- her risk review stored its answers for it (evidence.py answers), and they say that it
  touches no authentication, billing or isolation of one customer's data and changes no
  notification customers are sent;
- under a limit, that review judged the head commit and the level master's questions give
  its answers is within the limit.

The size of the change, the other areas of the code and the risk reviewer's other answers
hold nothing back. The answers are stored per commit, and the outcome ledger counts them for
the pull requests that qualified (ledger.py), so a rule can be added on evidence.

Usage:
    judy.py check <pull request>          the verdict now, and each rule that holds it back
    judy.py backtest [--since 2026-01-01] her finished pull requests: which ones change no
                                          protected area, and what people did on them
The repository comes from GH_REPO (owner/name), else example-org/monorepo.
"""
import argparse
import base64
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "github"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from evidence import EVIDENCE_BRANCH
# pylint: disable-next=wrong-import-position
from rest import (CI_WITNESS_WORKFLOW, PREVIEW_DEPLOY_JOB, PREVIEW_WORKFLOW,
                  REVIEW_EVENT_TRIGGERS, UNRELATED_WORKFLOWS, GhError)
# pylint: disable-next=wrong-import-position
from review_facts import (ANSWERED_CRITERIA, AUTOMATION_LOGINS, FACTS_FILE, FENCED_BLOCK,
                          HOLDS, answered_criterion, is_record)
# pylint: disable-next=wrong-import-position
from risk_level import LEVELS, AssessmentError, derive_level
# pylint: disable-next=wrong-import-position
from utils import gh as run_gh

AGENT_LOGIN = "alice-bot"
# The address of the git identity her sessions commit with.
AGENT_EMAIL = "alice-bot@example.com"
# The committer of the commits GitHub writes itself, such as an "Update branch" merge or rebase.
GITHUB_COMMITTER_EMAIL = "noreply@github.com"
# What the sweep reads from the repository variables ALICE_SELF_MERGE and
# ALICE_SELF_MERGE_MAX_RISK. `shadow` records the pull requests she would merge, where no
# reviewer sees it (the issue's hidden record, rounds.py), and merges none; it is what an
# unset variable means, so a sweep that sets neither variable runs the trial.
MODES = ("off", "shadow", "on")
DEFAULT_MODE = "shadow"
DEFAULT_MAX_RISK = 4
# A person keeps one pull request for their own approval: the label on the pull request or on
# its issue, or its name written in the issue or in a comment there. Words that ask for the
# same without naming it are Alice's to turn into the label at hand-over (alice skill).
HOLD_LABEL = "alice-block-automerge"
# How long the pull request must have been quiet before she merges it, counted from the sweep's
# notice on it at the earliest, so a person who wants a say gets one first.
HOLD = timedelta(hours=1)
# Opens the sweep's notice, which tells the pull request's watchers it will merge by itself.
NOTICE_MARK = "<!-- alice-self-merge-notice -->"
# Paths a person always approves. Her own: a change there could widen what she may merge. The
# reviewer: Bob is the one review of her pull requests, so a change to its prompt or code is not
# hers to merge. The settings and hooks every session loads are shared with developers' sessions,
# and count because hers load them too: they set what she may do without asking.
# The project's deployment: what builds, releases and publishes it, which a merge can run with
# cloud credentials or put in front of users before any release a person starts. A table
# definition or an access rule reaches production's data, which reverting the code does not
# restore, and a mistake in how people sign in opens or locks every account.
# TODO: the last three are examples: write the paths of your own deployment, database and
# authentication code, and add any other a person must always approve.
PROTECTED_PATHS = {
    "her own pipeline": r"^scripts/(alice|github)/|^routines/alice[^/]*/"
                        r"|^scripts/tests/test_(?!bob)",
    # Wherever they are installed: skills/, .claude/skills/, .agents/skills/; the subagents her
    # skills launch are alice-*.md files.
    "her own skills, manual and design": r"(^|/)skills/alice[^/]*/|(^|/)agents/alice-"
                                         r"|(^|/)skills/[^/]+/references/alice-"
                                         r"|^docs/(manual|design)\.md$",
    "the permissions and hooks her sessions load": r"^\.claude/(settings[^/]*\.json$|hooks/)",
    "the reviewer of her pull requests": r"^scripts/bob/|^\.github/workflows/bob-",
    "her own CI": r"^\.github/workflows/alice-",
    "the project's deployment": r"^(deploy|infra)/|(^|/)Dockerfile[^/]*$|\.tf$",
    "database table definitions and access rules": r"(^|/)(migrations|table_schemas)/",
    "authentication": r"(^|/)auth(entication)?/",
}
# The heading of the description's list of what must be done before the merge (/create-pr),
# with any text on the heading's own line.
BEFORE_MERGE = re.compile(r"^\*\*Before merge:?\*\*:?[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
# A list item, with its tick when it is a ticked task.
LIST_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+[.)]) (\[[xX]\])?")
# A line that starts the description's next block: a heading, a bold lead-in, a quote, an
# HTML element, or a rule.
NEXT_BLOCK = re.compile(r"#|\*\*|>|<|(?:[-*_][ \t]*){3,}$")
NOTHING_TO_DO = re.compile(r"(nothing|none)\.?", re.IGNORECASE)
# A fenced block that is a patch: marked as one, or with added lines.
PATCH = re.compile(r"\A```(?:diff|patch)\b|^\+(?!\+)", re.MULTILINE)
WORKFLOW_STEP = re.compile(r"workflow|\.github/", re.IGNORECASE)
# The conclusions of a workflow run that failed without starting a job.
FAILED_RUN = {"startup_failure", "failure", "timed_out", "action_required"}
# The answers to the Noise question that change no notification customers are sent: what they
# are told or shown in the product holds nothing back.
NOT_SENT = {"no", "yes"}
GREEN_CONCLUSIONS = {"success", "neutral", "skipped"}
# Bob's workflow and the job in it that reviews
# (https://github.com/alexandrosandre/bob-review-agent). TODO: another reviewer's workflow, job and
# event when yours is not Bob.
REVIEW_WORKFLOW = ".github/workflows/bob-review.yml"
REVIEW_JOB = "bob-review"
REVIEW_EVENT = "pull_request_target"
# `unstable` is GitHub's word for a check that is not green, and `blocked` for a rule of the
# branch not met yet, an open review thread among them. The checks are read here one by one,
# so that the preview deployment's can be left out, and open threads are her merge round's to
# settle (/lgtm): what holds a pull request here is a conflict or a state GitHub cannot tell.
MERGEABLE_STATES = {"clean", "unstable", "blocked"}
DECISIONS = "**Your decisions**"
LGTM = re.compile(r"\s*(@alice-bot\s+)?lgtm[.!]*\s*", re.IGNORECASE)


@dataclass
class Facts:  # pylint: disable=too-many-instance-attributes
    """One pull request as GitHub reports it now."""

    head: str
    draft: bool
    # GitHub's `mergeable_state`: `clean` or `unstable` when nothing but a check holds it.
    mergeable_state: str
    # Every path it changes, a renamed file's earlier path included.
    files: list[str]
    body: str
    # Whether the pull request's own CI ran on the head commit (rest.py's CI_WITNESS_WORKFLOW).
    ci_ran: bool
    # Whether Bob's review of the head commit finished (`bob_reviewed`).
    reviewed: bool
    # One per check on the head commit that counts (`counted_checks`); None while one has not
    # finished.
    check_conclusions: list[str | None]
    # Who reviewed, commented or pushed, other than Alice and the automations: a person's
    # approval decides from then on.
    acted: set[str]
    labels: set[str]
    last_activity: datetime
    # The latest answers her risk review stored for it (evidence.py answers); None when none.
    review: dict | None


@dataclass
class Verdict:
    """The answer for one head commit: it qualifies when nothing holds it back,
    and she may merge it herself from `ready_at`, when it has been quiet long enough."""

    commit: str
    level: str | None
    ready_at: datetime
    blockers: list[str] = field(default_factory=list)

    @property
    def go(self) -> bool:
        return not self.blockers


def protected(files: list[str]) -> list[str]:
    """The protected areas the files touch."""
    return [area for area, pattern in PROTECTED_PATHS.items()
            if any(re.search(pattern, path) for path in files)]


def review_level(review: dict | None) -> str | None:
    """The risk level master's questions give the stored answers; None with no stored review,
    or one today's questions cannot read."""
    if not review:
        return None
    try:
        return derive_level({"answers": review["answers"]})[0]
    except (AssessmentError, AttributeError, KeyError, TypeError):
        return None


def blockers(facts: Facts, max_risk: int | None) -> list[str]:
    """What holds the pull request back from a self-merge. `max_risk` is the highest level (1
    to 4) she may merge; None leaves the level out."""
    found = []
    if facts.draft:
        found.append("it is a draft")
    if HOLD_LABEL in facts.labels:
        found.append(f"a person set {HOLD_LABEL}")
    if facts.acted:
        found.append(f"{', '.join(sorted(facts.acted))} reviewed, commented or pushed, so a"
                     " person's approval decides")
    areas = protected(facts.files)
    if areas:
        found.append(f"it changes {', '.join(areas)}")
    if facts.mergeable_state not in MERGEABLE_STATES:
        found.append(f"GitHub reports it as {facts.mergeable_state}, which it cannot merge")
    if not facts.ci_ran or not facts.check_conclusions:
        found.append("its CI has not run on its head commit")
    elif any(conclusion not in GREEN_CONCLUSIONS for conclusion in facts.check_conclusions):
        found.append("a check on its head commit failed or has not finished")
    if not facts.reviewed:
        found.append("Bob has no finished review of its head commit")
    steps = steps_not_done(facts.body)
    if steps:
        found.append(f"its description lists {steps} steps for a person before the merge that"
                     " are not ticked as done")
    if workflow_change_unlisted(facts.body):
        found.append("its description hands over a workflow change that its Before merge list"
                     " does not carry")
    level = review_level(facts.review)
    if facts.review is None:
        found.append("her risk review stored no answers for it")
    elif level is None:
        found.append("its stored risk review gives no level by today's questions")
    elif answered_criterion(facts.review["answers"], *ANSWERED_CRITERIA["sensitive"]) != HOLDS:
        found.append("her risk review found authentication, billing or data isolation touched,"
                     " or could not rule it out")
    elif answered_criterion(facts.review["answers"], "noise", NOT_SENT) != HOLDS:
        found.append("her risk review found a notification customers are sent changed, or"
                     " could not rule it out")
    elif max_risk is not None and max_risk < len(LEVELS):
        # A later push, or a merge's conflict resolution, is nothing the review judged.
        if facts.review["commit"] != facts.head:
            found.append("her risk review judged an earlier commit, so its level is not the"
                         f" head's under the limit of {max_risk}")
        elif LEVELS.index(level) + 1 > max_risk:
            found.append(f"Risk {LEVELS.index(level) + 1} of 4 is above the limit of {max_risk}")
    return found


def before_merge_steps(body: str) -> list[tuple[bool, str]] | None:
    """The steps of the description's Before merge list, each as (done, its text): its list
    items, done when ticked, and text on the heading's own line, which cannot be ticked,
    unless it says there is nothing to do. The list runs to the description's next block,
    over blank lines, prose and fenced blocks, whose lines are no items. None with no such
    list."""
    body = body.replace("\r\n", "\n")
    heading = BEFORE_MERGE.search(body)
    if not heading:
        return None
    inline = heading[1].strip()
    steps = [(False, inline)] if inline and not NOTHING_TO_DO.fullmatch(inline) else []
    fenced = False
    for line in body[heading.end():].split("\n")[1:]:
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif fenced:
            continue
        elif NEXT_BLOCK.match(line):
            break
        else:
            item = LIST_ITEM.match(line)
            if item:
                steps.append((bool(item[1]), line[item.end():]))
    return steps


def steps_not_done(body: str) -> int:
    """How many steps of the description's Before merge list are not done."""
    return sum(1 for done, _ in before_merge_steps(body) or [] if not done)


def workflow_change_unlisted(body: str) -> bool:
    """Whether the description hands over a change to a workflow file, which she may not push,
    that its Before merge list does not carry as a step: it holds a fenced patch and names a
    file under `.github/`, in the patch or in the prose that introduces it, and no step of
    that list speaks of a workflow. With such a step, its tick decides, as for every other
    step."""
    body = body.replace("\r\n", "\n")
    handed_over = ".github/" in body and any(
        PATCH.search(block) for block in FENCED_BLOCK.findall(body))
    return handed_over and not any(
        WORKFLOW_STEP.search(text) for _, text in before_merge_steps(body) or [])


def verdict(facts: Facts, max_risk: int | None = DEFAULT_MAX_RISK) -> Verdict:
    return Verdict(facts.head, review_level(facts.review), facts.last_activity + HOLD,
                   blockers(facts, max_risk))


def notice(facts: Facts) -> str:
    """The sweep's comment that tells a pull request's watchers she will merge this commit, and
    what stays with them when she does."""
    remains = ""
    if DECISIONS in facts.body:
        remains += (" It lists decisions for its reviewer: she merges on the option she"
                    " recommends for each.")
    return (
        f"{NOTICE_MARK}\nAlice merges this pull request herself at commit {facts.head[:10]},"
        " with no person's approval, once it has been quiet for an hour. Judy, the check"
        " that decides it (`scripts/alice/judy.py`), found that nobody has acted on it, it changes"
        " no protected area, its checks are green and no step for a person is left undone."
        f"{remains} To keep it for your approval, review it, comment"
        f" on it or add `{HOLD_LABEL}`.")


def noticed(timeline: list[dict], sweep_actor: str, commit: str) -> bool:
    """Whether the sweep already posted its notice for this commit, in a comment nobody edited
    since: alice-bot can edit comments, and a new head gets a notice of its own."""
    return any(
        event.get("event") == "commented" and event["actor"]["login"] == sweep_actor
        and event.get("updated_at") == event.get("created_at")
        and (event.get("body") or "").startswith(NOTICE_MARK)
        and f"at commit {commit[:10]}," in event["body"]
        for event in timeline)


def asks_to_hold(issue_body: str | None, issue_timeline: list[dict]) -> bool:
    """Whether the issue's text, or a person's comment on it, names the hold label."""
    texts = [issue_body or ""] + [
        event.get("body") or "" for event in issue_timeline
        if event.get("event") == "commented" and is_person(event.get("actor"))]
    return any(HOLD_LABEL in text.lower() for text in texts)


def is_person(user: dict | None) -> bool:
    """Whether the account counts as a person acting: anyone but Alice and the automations. A
    deleted account, which GitHub sends as none, does not."""
    return bool(user) and user["login"] != AGENT_LOGIN and user["login"] not in AUTOMATION_LOGINS


def event_time(event: dict) -> datetime | None:
    """When a timeline event happened; None for the entries that carry no time of their own."""
    stamp = (event.get("submitted_at") or event.get("created_at")
             or (event.get("committer") or {}).get("date"))
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None


def person_pushed(event: dict) -> bool:
    """A commit a person made on her branch, a merge included, since one made by hand or in
    GitHub's web editor can carry their own edits: any commit but the ones she authored and
    either committed herself or had GitHub write (an "Update branch" rebase keeps her as
    author, and its force push still names whoever asked for it, see `acted`). A commit of
    hers a person amended or rebased names them as its committer."""
    if event.get("event") != "committed":
        return False
    author, committer = event["author"]["email"], event["committer"]["email"]
    hers = author == AGENT_EMAIL or author.endswith(f"+{AGENT_LOGIN}@users.noreply.github.com")
    return not (hers and committer in (AGENT_EMAIL, GITHUB_COMMITTER_EMAIL))


def acted(timeline: list[dict]) -> set[str]:
    """Who reviewed, commented or pushed, other than Alice and the automations."""
    found = set()
    for event in timeline:
        if event.get("event") == "reviewed" and is_person(event.get("user")):
            found.add(event["user"]["login"])
        elif event.get("event") == "commented" and is_person(event.get("actor")):
            found.add(event["actor"]["login"])
        elif event.get("event") in ("commit-commented", "line-commented"):
            found.update(comment["user"]["login"] for comment in event.get("comments") or []
                         if is_person(comment.get("user")))
        elif person_pushed(event):
            theirs = event["committer"]["email"] not in (AGENT_EMAIL, GITHUB_COMMITTER_EMAIL)
            found.add(event["committer" if theirs else "author"]["name"])
        elif event.get("event") == "head_ref_force_pushed" and is_person(event.get("actor")):
            found.add(event["actor"]["login"])
    return found


def last_activity(timeline: list[dict], created_at: str) -> datetime:
    times = [time for time in map(event_time, timeline) if time]
    return max(times, default=datetime.fromisoformat(created_at.replace("Z", "+00:00")))


def gh(repository: str, path: str, paginate: bool = False, missing_is_none: bool = False):
    """GitHub's answer for a path of the repository's API. Any failure is a RuntimeError, which
    the sweep reads as no self-merge this time: no answer in time, a refusal, or an answer that
    is not JSON."""
    arguments = ["api"] + (["--paginate", "--slurp"] if paginate else [])
    try:
        answer = json.loads(run_gh(arguments + [f"repos/{repository}/{path}"]))
    except GhError as error:
        if missing_is_none and "HTTP 404" in str(error):
            return None
        raise RuntimeError(str(error)) from error
    except ValueError as error:
        raise RuntimeError(f"gh api {path} answered no JSON") from error
    return [item for page in answer for item in page] if paginate else answer


def counted_checks(check_runs: list[dict], workflow_runs: list[dict],
                   statuses: list[dict]) -> list[str | None]:
    """The conclusion of each check on a commit that counts: its check runs, its commit
    statuses, one unfinished entry per workflow run still under way, whose later jobs may not
    have a check run yet, and the conclusion of a run of the change's own CI that failed
    with no check run at all, as after a startup failure. As `wait-checks` does (rest.py), the
    runs a review or a comment started and Alice's nudge are left out with their jobs' checks,
    since they test nothing on the head and a skipped one would read as green, and so is the
    preview workflow's deploy job, which fails for reasons outside the branch, with the run it
    keeps open. Bob's runs are left out too: `bob_reviewed` alone says whether its review of
    the head finished, so a second run of its that was cancelled holds nothing."""
    def suites(keep) -> set[int]:
        return {run["check_suite_id"] for run in workflow_runs if keep(run)}
    untested = suites(lambda run: run["event"] in REVIEW_EVENT_TRIGGERS
                      or run["path"].split("@")[0] in UNRELATED_WORKFLOWS | {REVIEW_WORKFLOW})
    previews = suites(lambda run: run["path"].split("@")[0] == PREVIEW_WORKFLOW)
    # A preview run stays open while it deploys; before that, its image builds may still be
    # about to register.
    deploying = {run["check_suite"]["id"] for run in check_runs
                 if run["name"] == PREVIEW_DEPLOY_JOB and run["check_suite"]["id"] in previews}
    under_way = [None for run in workflow_runs if run["status"] != "completed"
                 and run["check_suite_id"] not in untested | deploying]
    reported = {run["check_suite"]["id"] for run in check_runs}
    silent = [run["conclusion"] for run in workflow_runs
              if run["conclusion"] in FAILED_RUN and run["event"] in ("pull_request", "push")
              and run["check_suite_id"] not in untested | previews | reported]
    return [
        run["conclusion"] for run in check_runs
        if run["check_suite"]["id"] not in untested
        and not (run["name"] == PREVIEW_DEPLOY_JOB and run["check_suite"]["id"] in previews)
    ] + [status["state"] if status["state"] == "success" else None
         for status in statuses] + under_way + silent


def ci_ran(workflow_runs: list[dict]) -> bool:
    """Whether the pull request's CI registered and ran on the commit: the workflow that runs
    on every head of a pull request, and on nothing else, succeeded there. One cancelled before
    any job started proves nothing."""
    return any(run["path"].split("@")[0] == CI_WITNESS_WORKFLOW
               and run["conclusion"] == "success" for run in workflow_runs)


def bob_reviewed(check_runs: list[dict], workflow_runs: list[dict]) -> bool:
    """Whether Bob's review of the commit finished: the review job of its workflow succeeded
    there. Bob is the one review of her pull requests, so a commit it never saw (its workflow
    off, a draft's skipped run, a failed one) was reviewed by nobody. What became of its
    findings is not read: her review and merge rounds settle those, and a merge of master she
    pushes after the go is not read again. Only a run its own event started counts: that event
    runs master's copy of the workflow, never the branch's."""
    bob_suites = {run["check_suite_id"] for run in workflow_runs
                  if run["path"].split("@")[0] == REVIEW_WORKFLOW
                  and run["event"] == REVIEW_EVENT}
    return any(run["name"] == REVIEW_JOB and run["conclusion"] == "success"
               and run["check_suite"]["id"] in bob_suites for run in check_runs)


def stored_review(repository: str, number: int) -> dict | None:
    """The latest answers her risk review stored for the pull request, on any of its commits
    (evidence.py answers); None when it stored none that `is_record` accepts."""
    folder = f"pr-{number}"
    commits = gh(repository, f"contents/{folder}?ref={EVIDENCE_BRANCH}", missing_is_none=True)
    # A file pushed where the folder belongs answers as one object, not a listing.
    if not isinstance(commits, list):
        return None
    stored = [
        entry["path"]
        for commit in commits
        if commit["type"] == "dir" and re.fullmatch(r"[0-9a-f]{40,64}", commit["name"])
        for entry in gh(repository, f"contents/{commit['path']}?ref={EVIDENCE_BRANCH}")
        if entry["type"] == "file" and FACTS_FILE.match(entry["name"])]
    if not stored:
        return None
    # The file's name carries when it was recorded.
    latest = max(stored, key=lambda path: path.rpartition("/")[2])
    content = gh(repository, f"contents/{latest}?ref={EVIDENCE_BRANCH}")["content"]
    try:
        record = json.loads(base64.b64decode(content))
    except ValueError:
        return None
    return record if is_record(record, latest) else None


def read_facts(repository: str, number: int, timeline: list[dict] | None = None,
               labels: set[str] | None = None) -> Facts:
    """The pull request's facts, read from GitHub. `timeline` and `labels` are the sweep's own
    reading (its labels count only a person's changes); without them they are read here."""
    pull = gh(repository, f"pulls/{number}")
    head = pull["head"]["sha"]
    if timeline is None:
        timeline = gh(repository, f"issues/{number}/timeline?per_page=100", paginate=True)
    if labels is None:
        labels = {label["name"] for label in pull["labels"]}
    files = gh(repository, f"pulls/{number}/files?per_page=100", paginate=True)
    # GitHub lists at most 3,000 files: past that, a protected path could go unlisted.
    if pull["changed_files"] > len(files):
        raise RuntimeError(f"#{number} changes {pull['changed_files']} files, more than listed")
    check_runs = gh(repository, f"commits/{head}/check-runs?per_page=100")
    workflow_runs = gh(repository, f"actions/runs?head_sha={head}&per_page=100")
    statuses = gh(repository, f"commits/{head}/status?per_page=100")
    # A page holds 100: a commit with more would have checks that were never read.
    for listing, key in ((check_runs, "check_runs"), (workflow_runs, "workflow_runs"),
                         (statuses, "statuses")):
        if listing["total_count"] > len(listing[key]):
            raise RuntimeError(f"{head[:10]} has more than 100 {key.replace('_', ' ')}")
    return Facts(
        head=head, draft=pull["draft"],
        mergeable_state=pull.get("mergeable_state") or "unknown",
        files=changed_paths(files), body=pull["body"] or "",
        ci_ran=ci_ran(workflow_runs["workflow_runs"]),
        reviewed=bob_reviewed(check_runs["check_runs"], workflow_runs["workflow_runs"]),
        check_conclusions=counted_checks(
            check_runs["check_runs"], workflow_runs["workflow_runs"], statuses["statuses"]),
        acted=acted(timeline), labels=labels,
        last_activity=last_activity(timeline, pull["created_at"]),
        review=stored_review(repository, number),
    )


def changed_paths(files: list[dict]) -> list[str]:
    """Every path a pull request's files entry names: a file moved out of a protected area
    still counts as a change there."""
    return [path for file in files
            for path in (file["filename"], file.get("previous_filename")) if path]


def first_reaction(pull: dict, reviews: list[dict], comments: list[dict],
                   timeline: list[dict]) -> str:
    """What a person first did on a finished pull request: `approved` with no word, `approved
    with remarks`, `commented`, `asked for changes`, `pushed`, `closed` or `nothing`."""
    found = []
    for review in reviews:
        if not is_person(review.get("user")) or not review.get("submitted_at"):
            continue
        text = (review.get("body") or "").strip()
        plain = not text or LGTM.fullmatch(text)
        kind = {"APPROVED": "approved" if plain else "approved with remarks",
                "CHANGES_REQUESTED": "asked for changes",
                "COMMENTED": "approved" if text and LGTM.fullmatch(text) else "commented",
                }.get(review["state"])
        if kind and (text or review["state"] != "COMMENTED"):
            found.append((review["submitted_at"], kind))
    for comment in comments:
        if is_person(comment.get("user")):
            body = (comment.get("body") or "").strip()
            found.append((comment["created_at"], "approved" if LGTM.fullmatch(body)
                          else "commented"))
    for event in timeline:
        if person_pushed(event):
            found.append((event["committer"]["date"], "pushed"))
        if (event.get("event") == "closed" and not pull.get("merged_at")
                and is_person(event.get("actor"))):
            found.append((event["created_at"], "closed"))
    return min(found)[1] if found else "nothing"


def backtest_row(repository: str, number: int) -> dict:
    pull = gh(repository, f"pulls/{number}")
    files = changed_paths(gh(repository, f"pulls/{number}/files?per_page=100", paginate=True))
    timeline = gh(repository, f"issues/{number}/timeline?per_page=100", paginate=True)
    reviews = gh(repository, f"pulls/{number}/reviews?per_page=100", paginate=True)
    comments = gh(repository, f"issues/{number}/comments?per_page=100", paginate=True)
    return {
        "number": number, "title": pull["title"], "areas": protected(files),
        "outcome": "merged" if pull.get("merged_at") else "closed",
        "reaction": first_reaction(pull, reviews, comments, timeline),
    }


def backtest(repository: str, since: str) -> int:
    """Her finished pull requests since then, judged by the one rule a past pull request can
    still be judged by, its files (its checks, threads, hold and who had acted by then are
    gone), against what a person first did on each."""
    listed = run_gh(
        ["api", "--paginate", "--slurp", "-X", "GET", "search/issues", "-f",
         f"q=repo:{repository} is:pr is:closed author:{AGENT_LOGIN} created:>={since}",
         "-f", "per_page=100"])
    numbers = sorted(item["number"] for page in json.loads(listed) for item in page["items"])
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(lambda number: backtest_row(repository, number), numbers))
    through = [row for row in rows if not row["areas"]]
    print(f"{len(rows)} finished pull requests since {since};"
          f" {len(through)} change no protected area:\n")
    for row in through:
        print(f"  #{row['number']} {row['outcome']}, a person first: {row['reaction']}"
              f" | {row['title'][:70]}")
    for name, group in (("no protected area", through),
                        ("kept for a person", [row for row in rows if row["areas"]])):
        reactions = Counter(row["reaction"] for row in group)
        print(f"\n{name} ({len(group)}): "
              + ", ".join(f"{kind} {count}" for kind, count in reactions.most_common()))
    held = Counter(area for row in rows for area in row["areas"])
    print("\nthe protected areas that kept the others:")
    for area, count in held.most_common():
        print(f"  {count}  {area}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("pull_request", type=int)
    check.add_argument("--max-risk", type=int, default=DEFAULT_MAX_RISK)
    back = commands.add_parser("backtest")
    back.add_argument("--since", default="2026-01-01")
    args = parser.parse_args()
    repository = os.environ.get("GH_REPO", "example-org/monorepo")
    if args.command == "backtest":
        return backtest(repository, args.since)
    result = verdict(read_facts(repository, args.pull_request), args.max_risk)
    if result.go:
        now = datetime.now(timezone.utc)
        when = "now" if result.ready_at <= now else f"from {result.ready_at:%H:%M} UTC"
        print(f"#{args.pull_request}: she may merge {result.commit[:10]} herself {when}"
              f" (Risk {result.level}), an hour after the sweep's notice at the earliest")
        return 0
    print(f"#{args.pull_request}: waits for a person's approval, because")
    for blocker in result.blockers:
        print(f"  - {blocker}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
