#!/usr/bin/env python3
"""Alice's outcome ledger: what became of each issue she worked and each PR she opened.

Built from GitHub alone (design: `docs/design.md`, D12), through
repository-scoped REST calls that Claude Code's GitHub proxy also serves (no GraphQL).
Read-only. Per agent PR it records the outcome 30 days on (merged, reverted, closed, or still
open), days to merge, review rounds, human follow-up commits, and the risk level the PR
declared; per issue, whether it ended in a merged PR, and the merge rate per issue type; per
validation round on her issues (D47), the verdict she posted on how her merged PR does in
production; and per PR with stored review answers, whether the commit that was handed
over met the criteria of D53 (review_facts.py), beside what people first did with it.

Usage:
    python scripts/alice/ledger.py --since 2026-01-01           # text report
    python scripts/alice/ledger.py --since 2026-01-01 --json    # one JSON document
    python scripts/alice/ledger.py --since 2026-01-01 --agent someone   # another author's PRs

An issue is Alice's when it is assigned to her or one of her PRs names it (`Fixes #n`,
`Part of #n`). A PR counts as reverted when a merged PR reverts it, or a master commit reverts
its merge commit, within 30 days of its merge. Besides the PRs opened since `--since`, the ledger
lists the agent's older PRs that a revert in that window undid, so a weekly run that starts where
the last one stopped still sees a revert that came after it; they are marked and left out of the
window's figures and issues, which earlier runs counted.

A validation round is a `validate` line in the round record the sweep keeps at the end of the
issue's description (rounds.py), and its verdict is the first comment of hers after it, before
the sweep's next round on the issue, whose first line opens with one of the four verdicts
`alice-validate-after-release` names, worded exactly; a "Working as intended" line that also
mentions follow-ups does not count, so the learning pass reads it. Each round is its own row, a
continued one included; see `validation_rounds` for when a round without a verdict is `running`
and when it stopped. The record is read from the current description, since GraphQL, which reads
the edit history the sweep trusts, is closed behind the cloud proxy: a description rewritten
without its record loses that issue's rounds here (D52).
"""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'github'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from rest import linked_issue_numbers
# pylint: disable-next=wrong-import-position
from rounds import Finding, Round, record_in
# pylint: disable-next=wrong-import-position
from evidence import EVIDENCE_BRANCH
# pylint: disable-next=wrong-import-position
from review_facts import (FACTS_FILE, HOLDS, criteria, excluded_files, first_person_event,
                          first_reaction, handed_over_commit, handed_over_facts, is_person,
                          is_record, leaves_workflow_change, qualifies)

REPO = os.environ.get('GH_REPO', 'example-org/monorepo')
AGENT = 'alice-bot'
OUTCOME_WINDOW = timedelta(days=30)
# Triage's type labels (D13), in the order a multi-labeled issue is classed by.
ISSUE_TYPES = ['Bug', 'Enhancement', 'Chore', 'Proposal', 'Epic']
LEVELS = ['Low', 'Moderate', 'Elevated', 'High']

_RISK_SECTION = re.compile(r'^#{1,6}\s*Risk\b.*?(?=^#{1,6}\s|\Z)', re.IGNORECASE | re.MULTILINE
                           | re.DOTALL)
_RISK_TITLE = re.compile(r'\bRisk \d of \d \((Low|Moderate|Elevated|High)\)', re.IGNORECASE)
_REVERTS_PR = re.compile(r'\bReverts\s+(?:[\w.-]+/[\w.-]+)?#(\d+)', re.IGNORECASE)
_REVERTS_COMMIT = re.compile(r'This reverts commit ([0-9a-f]{7,40})', re.IGNORECASE)
# A squash merge's title ends in `(#n)`, and a revert keeps it at the end of its own title.
_PR_NUMBER_IN_TITLE = re.compile(r'\(#(\d+)\)"?\s*$')
# The sweep's token acts as this login; `scripts/alice/sweep.py` imports it.
SWEEP_ACTOR = 'github-actions[bot]'
WORKING_LABEL = 'alice-working'
# The sweep's mark on a PR it started a self-merge round for (`scripts/alice/judy.py`).
SELF_MERGE_LABEL = 'alice-self-merge'
# The verdicts a validation round's comment opens with (`alice-validate-after-release`), keyed by
# how the ledger names them. A critical one opens with an @mention of each reviewer first.
VERDICTS = {'working as intended': 'Working as intended',
            'working, with follow-ups': 'Working, with follow-ups',
            'critical': 'Critical', 'not running yet': 'Not running yet'}
NO_VERDICT = 'no verdict'
RUNNING = 'running'
# What may come before the verdict: @mentions, "and", emphasis, list markers, dashes, emoji.
_VERDICT_PREFIX = re.compile(r'^(?:@[\w-]+|and\b|[^\w@]+)\s*', re.IGNORECASE)
# The skill writes "Critical: <what>" and "Not running yet: <what it waits for>"; without the
# colon the words open ordinary sentences ("Critical path note").
_VERDICT_LINE = re.compile(r'^(working as intended|working, with follow-ups)(?![\w-])'
                           r'|^(critical|not running yet)\s*:', re.IGNORECASE)


@dataclass
class DeclaredLevel:
    """The risk level a PR declared in its Risk section, if any."""
    level: Optional[str]


@dataclass
class PullRequestOutcome:
    """One agent PR, 30 days on."""
    number: int
    title: str
    url: str
    created_at: str
    outcome: str  # merged | reverted | closed | open | pending
    days_to_merge: Optional[float]
    review_rounds: int
    human_reviews: int
    human_follow_up_commits: int
    declared_level: DeclaredLevel
    linked_issues: List[int]
    # When it ended: merged or closed (closed_at), and the revert's landing when one undid it.
    closed_at: Optional[str] = None
    reverted_by: Optional[str] = None
    reverted_at: Optional[str] = None
    # Opened before the ledger's window and listed because a revert in it undid the PR.
    opened_before_window: bool = False
    # 'self-merged' when she merged it with no person's approval, 'would merge' when Judy
    # found she would have and a person's approval still decided (shadow mode, or a level above
    # the limit), else None.
    self_merge: Optional[str] = None
    # What people first did with it (straight | reacted | closed, None while nobody has acted);
    # read only for a PR with stored review answers.
    first_reaction: Optional[str] = None
    # Whether it met the criteria of D53 (`criteria_met`), None when no review answers were
    # stored for it.
    criteria_met: Optional[Dict[str, Any]] = None


@dataclass
class IssueOutcome:
    """One issue Alice worked, and what her PRs for it became."""
    number: int
    title: str
    issue_type: Optional[str]
    pull_requests: List[int] = field(default_factory=list)
    outcome: str = 'no PR'  # merged | reverted | closed | open | pending | no PR


@dataclass
class ValidationVerdict:
    """One validation round on her issue and the verdict she posted on it, if any."""
    issue: int
    pull_request: int
    started_at: str
    verdict: str  # a key of VERDICTS, RUNNING while its session works, else NO_VERDICT
    first_line: Optional[str] = None
    comment_url: Optional[str] = None
    posted_at: Optional[str] = None
    # When a round without a verdict stopped (validation_rounds); None otherwise.
    ended_at: Optional[str] = None
    # The level the validated PR declared.
    declared_level: DeclaredLevel = field(
        default_factory=lambda: DeclaredLevel(level=None))
    # The issue's reopen and close events from the round's start to the sweep's next start on
    # the issue, oldest first, as {event, actor, at}: what her verdict's issue line is checked
    # against.
    issue_state_events: List[Dict[str, str]] = field(default_factory=list)


# The learning pass's branches (routines/alice-learn-from-outcomes/PROMPT.md).
LEARNING_PASS_BRANCH = 'alice-learn-from-outcomes-'


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def linked_issues(body: Optional[str]) -> List[int]:
    """The issues a PR body's lines declare with `Fixes #n`, `Closes #n`, `Resolves #n` or
    `Part of #n`, as `scripts/github/rest.py` reads them."""
    return sorted(linked_issue_numbers(body))


def declared_level(body: Optional[str]) -> DeclaredLevel:
    """The risk level the PR's Risk section declares ("Risk n of 4 (Level)"), or None."""
    risk = _RISK_SECTION.search(body or '')
    title = _RISK_TITLE.search(risk.group(0)) if risk else None
    if not title:
        return DeclaredLevel(level=None)
    return DeclaredLevel(level=next(name for name in LEVELS
                                    if name.lower() == title.group(1).lower()))


def review_rounds(reviews: Iterable[Dict[str, Any]], agent: str) -> Tuple[int, int]:
    """Review rounds (distinct head commits someone other than the agent reviewed, bots
    included) and the number of reviews people submitted."""
    others = [review for review in reviews
              if review.get('user') and review['user']['login'] != agent]
    rounds = {review['commit_id'] for review in others if review.get('commit_id')}
    human_reviews = sum(1 for review in others if is_person(review['user'], agent))
    return len(rounds), human_reviews


def human_follow_up_commits(commits: Iterable[Dict[str, Any]], agent: str) -> int:
    """Commits a person added to the agent's PR, not counting merges of another branch in."""
    return sum(1 for commit in commits
               if len(commit.get('parents', [])) < 2 and is_person(commit.get('author'), agent))


def _reverted_numbers(revert_pull_request: Dict[str, Any]) -> Set[int]:
    """The PRs a revert PR names: `Reverts owner/repo#n` in its body, or the `(#n)` its title
    keeps from a squash merge."""
    return {int(number) for number in
            _REVERTS_PR.findall(revert_pull_request.get('body') or '')
            + _PR_NUMBER_IN_TITLE.findall(revert_pull_request['title'])}


def find_revert(pull_request: Dict[str, Any], revert_pull_requests: List[Dict[str, Any]],
                master_commits: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """What reverted a merged PR within the outcome window, as a PR or commit reference, and
    when it landed."""
    if not pull_request.get('merged_at'):
        return None
    merged_at = parse_time(pull_request['merged_at'])
    deadline = merged_at + OUTCOME_WINDOW
    for candidate in revert_pull_requests:
        if not candidate.get('merged_at'):
            continue
        reverted = _reverted_numbers(candidate)
        title_match = candidate['title'].strip() == f'Revert "{pull_request["title"].strip()}"'
        if (pull_request['number'] in reverted or title_match) and (
                merged_at <= parse_time(candidate['merged_at']) <= deadline):
            return f'#{candidate["number"]}', candidate['merged_at']
    merge_sha = pull_request.get('merge_commit_sha') or ''
    for commit in master_commits:
        committed_at = parse_time(commit['commit']['committer']['date'])
        if not merged_at <= committed_at <= deadline:
            continue
        for reverted_sha in _REVERTS_COMMIT.findall(commit['commit']['message']):
            if merge_sha.startswith(reverted_sha):
                return commit['sha'][:10], commit['commit']['committer']['date']
    return None


def reverted_pull_request_numbers(revert_pull_requests: List[Dict[str, Any]],
                                  master_commits: List[Dict[str, Any]],
                                  pulls_of_commit: Callable[[str], List[int]]) -> Set[int]:
    """The PRs that merged revert PRs and master revert commits undid, as numbers."""
    numbers: Set[int] = set()
    for candidate in revert_pull_requests:
        if candidate.get('merged_at'):
            numbers.update(_reverted_numbers(candidate))
    for commit in master_commits:
        for reverted_sha in _REVERTS_COMMIT.findall(commit['commit']['message']):
            numbers.update(pulls_of_commit(reverted_sha))
    return numbers


def verdict_line(body: str) -> Optional[Tuple[str, str]]:
    """The verdict a validation comment opens with, as (VERDICTS key, the line), else None.
    The first line with words counts, after any @mentions, emphasis or list marker before it,
    and must open with a verdict exactly as VERDICTS words it. A "Working as intended" line that
    mentions follow-ups is None too: whether it has some is for the learning pass to read."""
    for line in body.splitlines():
        stripped = line.strip()
        while (shorter := _VERDICT_PREFIX.sub('', stripped, count=1)) != stripped:
            stripped = shorter
        if not stripped:
            continue
        match = _VERDICT_LINE.match(stripped)
        if not match:
            return None
        verdict = (match.group(1) or match.group(2)).lower()
        if verdict == 'working as intended' and 'follow' in stripped.lower():
            return None
        return verdict, stripped
    return None


def validation_rounds(issue_number: int, starts: List[Round], comments: List[Dict[str, Any]],
                      events: List[Dict[str, Any]], agent: str,
                      since: datetime) -> List[ValidationVerdict]:
    """The validation rounds among `starts`, the rounds the sweep started on the issue, oldest
    first, each with the first verdict she posted before the sweep's next round on the issue.
    One row per round: a stalled round that a person's request continued shows as its own `no
    verdict` row before the continued one. Without a verdict, the issue's latest round is RUNNING
    while the issue's `events` show `alice-working` last added; any other round stopped
    (`ended_at`) when `alice-working` last came off the issue before the sweep's next round on it
    (a stall mark, her hand-over or a person removing the claim all do; a removal put straight
    back is not the end), else at that next round. A round is kept when its verdict, its stop,
    or else its start falls on or after `since`."""
    starts = sorted(starts, key=lambda start: start.at)
    comments = sorted(comments, key=lambda comment: comment['created_at'])
    claim_events = sorted((event for event in events
                           if event['event'] in ('labeled', 'unlabeled')
                           and event['label']['name'] == WORKING_LABEL),
                          key=lambda event: parse_time(event['created_at']))
    stops = [parse_time(event['created_at']) for event in claim_events
             if event['event'] == 'unlabeled']
    claimed = bool(claim_events) and claim_events[-1]['event'] == 'labeled'
    state_events = sorted((event for event in events if event['event'] in ('reopened', 'closed')),
                          key=lambda event: parse_time(event['created_at']))
    rounds: List[ValidationVerdict] = []
    for position, start in enumerate(starts):
        if start.validates is None:
            continue
        started = start.at
        following = starts[position + 1].at if position + 1 < len(starts) else None
        found = ValidationVerdict(issue=issue_number, pull_request=start.validates,
                                  started_at=started.isoformat().replace('+00:00', 'Z'),
                                  verdict=NO_VERDICT)
        found.issue_state_events = [
            # GitHub sends no actor once the account was deleted.
            {'event': event['event'],
             'actor': event['actor']['login'] if event['actor'] else 'a deleted account',
             'at': event['created_at']}
            for event in state_events if parse_time(event['created_at']) >= started
            and (following is None or parse_time(event['created_at']) < following)]
        for comment in comments:
            posted = parse_time(comment['created_at'])
            if posted < started or (following is not None and posted >= following):
                continue
            verdict = (comment['user'] and comment['user']['login'] == agent
                       and verdict_line(comment['body']))
            if verdict:
                found.verdict, found.first_line = verdict
                found.comment_url, found.posted_at = comment['html_url'], comment['created_at']
                break
        if found.verdict == NO_VERDICT and claimed and following is None:
            found.verdict = RUNNING
        elif found.verdict == NO_VERDICT:
            ends = [stop for stop in stops
                    if stop >= started and (following is None or stop < following)]
            stopped = max(ends) if ends else following
            if stopped:
                found.ended_at = stopped.isoformat().replace('+00:00', 'Z')
        if parse_time(found.posted_at or found.ended_at or found.started_at) >= since:
            rounds.append(found)
    return rounds


def pull_request_outcome(pull_request: Dict[str, Any], reverted_by: Optional[str],
                         now: datetime) -> str:
    """merged, reverted or closed as decided within 30 days; open past them; pending before."""
    if reverted_by:
        return 'reverted'
    if pull_request.get('merged_at'):
        return 'merged'
    if pull_request['state'] == 'closed':
        return 'closed'
    if now - parse_time(pull_request['created_at']) < OUTCOME_WINDOW:
        return 'pending'
    return 'open'


def would_merge(issues: Iterable[Dict[str, Any]]) -> Set[int]:
    """The PRs Judy found Alice would have merged herself, from the hidden records of their
    issues, where the sweep writes it while she posts no notice (`scripts/alice/judy.py`)."""
    return {entry.pull_request for issue in issues for entry in record_in(issue['body']) or []
            if isinstance(entry, Finding) and entry.kind == 'would-merge'}


def issue_type(labels: Iterable[Dict[str, Any]]) -> Optional[str]:
    names = {label['name'] for label in labels}
    return next((name for name in ISSUE_TYPES if name in names), None)


def issue_outcome(pull_request_outcomes: List[str], issue_state: str) -> str:
    """The issue's outcome from its PRs': a merge that held wins, then a revert, then work in
    flight, then a close. With no PR, a closed issue ended in findings or an answer (`no PR`),
    and an open one is still being worked (`pending`)."""
    for outcome in ('merged', 'reverted', 'pending', 'open', 'closed'):
        if outcome in pull_request_outcomes:
            return outcome
    return 'no PR' if issue_state == 'closed' else 'pending'


def summarize(issues: List[IssueOutcome], pull_requests: List[PullRequestOutcome]
              ) -> Dict[str, Any]:
    """The report's figures. Rates count decided issues only: pending ones have no outcome yet.
    PRs opened before the window are left out: earlier runs counted them."""
    pull_requests = [pr for pr in pull_requests if not pr.opened_before_window]
    decided = [issue for issue in issues if issue.outcome != 'pending']
    by_type: Dict[str, Counter] = defaultdict(Counter)
    for issue in decided:
        by_type[issue.issue_type or 'no type'][issue.outcome] += 1
    merged_days = [pr.days_to_merge for pr in pull_requests if pr.days_to_merge is not None]
    level_outcomes: Dict[str, Counter] = defaultdict(Counter)
    for pr in pull_requests:
        level_outcomes[pr.declared_level.level or 'undeclared'][pr.outcome] += 1
    # What became of the PRs that qualified under Judy's rules. For the ones a person still
    # approved, a merge on a single review with no commit of theirs is the closest GitHub-only
    # sign that the reviewer added nothing; the learning pass reads the rest. The criteria of
    # D53 are counted for the same PRs, to show which would have been worth a rule.
    self_merge: Dict[str, Counter] = defaultdict(Counter)
    for pr in pull_requests:
        if not pr.self_merge:
            continue
        counts = self_merge[pr.self_merge]
        counts[pr.outcome] += 1
        if (pr.outcome == 'merged' and pr.human_reviews <= 1
                and not pr.human_follow_up_commits):
            counts['merged on at most one review, no commit of a person'] += 1
        # A self-merge has no reaction to read: no person acted before it merged.
        if pr.first_reaction and pr.self_merge == 'would merge':
            counts[f'first reaction {pr.first_reaction}'] += 1
        for name, result in ((pr.criteria_met or {}).get('criteria') or {}).items():
            if result != HOLDS:
                counts[f'criterion of D53 not held: {name}'] += 1
    judged = [pr for pr in pull_requests if pr.criteria_met and pr.criteria_met['criteria']]
    qualifying = [pr for pr in judged if pr.criteria_met['qualifies']]
    not_held: Counter = Counter(
        name for pr in judged for name, result in pr.criteria_met['criteria'].items()
        if result != HOLDS)
    return {
        'criteria_met': {
            'with_stored_answers': sum(1 for pr in pull_requests if pr.criteria_met),
            'judged_at_hand_over': len(judged),
            'qualifying': [pr.number for pr in qualifying],
            'qualifying_by_first_reaction': dict(Counter(
                pr.first_reaction or 'none yet' for pr in qualifying)),
            'qualifying_by_outcome': dict(Counter(pr.outcome for pr in qualifying)),
            'qualifying_with_human_follow_up_commits': sum(
                1 for pr in qualifying if pr.human_follow_up_commits),
            'not_held_by_criterion': dict(not_held),
        },
        'issues': len(issues),
        'decided_issues': len(decided),
        'issues_ending_in_merged_pr': sum(1 for issue in decided if issue.outcome == 'merged'),
        'merge_rate_by_issue_type': {
            name: {'merged': counts['merged'], 'decided': sum(counts.values())}
            for name, counts in sorted(by_type.items())},
        'pull_requests_by_outcome': dict(Counter(pr.outcome for pr in pull_requests)),
        'median_days_to_merge': sorted(merged_days)[len(merged_days) // 2] if merged_days else None,
        'outcomes_by_declared_level': {
            level: dict(counts)
            # By risk; undeclared PRs last.
            for level, counts in sorted(
                level_outcomes.items(),
                key=lambda entry: (LEVELS.index(entry[0]) if entry[0] in LEVELS else len(LEVELS),
                                   entry[0]))
        },
        'self_merge': {mark: dict(counts) for mark, counts in sorted(self_merge.items())},
    }


# ── GitHub ───────────────────────────────────────────────────────────────────────────────────

def github(path: str) -> Any:
    """One REST GET through `gh api`; a list answer is read page by page into a single list.

    Pages are requested by number: `gh api --paginate` follows the `Link` header to
    `repositories/{id}/...` URLs, which Claude Code's GitHub proxy refuses.
    """
    separator = '&' if '?' in path else '?'
    items: List[Any] = []
    page = 1
    while True:
        answer = json.loads(subprocess.run(
            ['gh', 'api', f'{path}{separator}per_page=100&page={page}'], check=True,
            capture_output=True, text=True).stdout)
        if not isinstance(answer, list):
            return answer
        items.extend(answer)
        if len(answer) < 100:
            return items
        page += 1


def github_or_none(path: str) -> Any:
    """`github(path)`, or None when GitHub refuses it (a 404 or a 422)."""
    try:
        return github(path)
    except subprocess.CalledProcessError:
        return None


def github_pages_until(path: str, since: datetime, key: str = 'created_at'
                       ) -> List[Dict[str, Any]]:
    """Pages of a newest-first list, stopping at the first item older than `since`."""
    items: List[Dict[str, Any]] = []
    page = 1
    while True:
        separator = '&' if '?' in path else '?'
        batch = json.loads(subprocess.run(
            ['gh', 'api', f'{path}{separator}per_page=100&page={page}'], check=True,
            capture_output=True, text=True).stdout)
        items.extend(item for item in batch if parse_time(item[key]) >= since)
        if len(batch) < 100 or parse_time(batch[-1][key]) < since:
            return items
        page += 1


def is_agent_work(pull_request: Dict[str, Any], agent: str) -> bool:
    """A PR the agent opened for an issue: the learning pass's own weekly PRs are not her work,
    though an Alice account opens them."""
    return (pull_request['user']['login'] == agent
            and not pull_request['head']['ref'].startswith(LEARNING_PASS_BRANCH))


def review_facts_paths(repo: str) -> Dict[int, List[str]]:
    """Where the evidence branch holds stored review answers, per PR number. One call for the
    whole branch: the contents API lists a folder in one answer of at most 1,000 entries and
    ignores `page`."""
    try:
        tree = github(f'repos/{repo}/git/trees/{EVIDENCE_BRANCH}?recursive=1')
    except subprocess.CalledProcessError as error:
        # The branch exists only once some evidence was stored.
        if 'HTTP 404' in error.stderr:
            return {}
        raise
    if tree.get('truncated'):
        raise RuntimeError(f'the {EVIDENCE_BRANCH} tree is too large for one listing')
    paths: Dict[int, List[str]] = defaultdict(list)
    for entry in tree['tree']:
        folder, _, name = entry['path'].rpartition('/')
        target = re.fullmatch(r'pr-(\d+)/[0-9a-f]{40,64}', folder)
        if target and entry['type'] == 'blob' and FACTS_FILE.match(name):
            paths[int(target.group(1))].append(entry['path'])
    return paths


def stored_review_facts(repo: str, paths: List[str]) -> List[Dict[str, Any]]:
    """The review answers stored at those paths; a file `evidence.py answers` could not have
    written is left out."""
    records = []
    for path in paths:
        stored = github(f'repos/{repo}/contents/{path}?ref={EVIDENCE_BRANCH}')
        try:
            record = json.loads(base64.b64decode(stored['content']))
        except ValueError:
            continue
        if is_record(record, path):
            records.append(record)
    return records


def criteria_met(records: List[Dict[str, Any]], handed_over_until: Optional[str],
                 commits: List[Dict[str, Any]], head_files: List[str],
                 description: Optional[str],
                 files_of: Callable[[str], Optional[List[str]]], agent: str
                 ) -> Optional[Dict[str, Any]]:
    """Whether a PR met the criteria of D53 at the commit that was handed over (see
    `handed_over_commit`; `handed_over_until` is a person's first event, or the PR's end),
    judged by the review answers stored for that commit by then; None without stored answers.

    The handed-over commit is judged, not the head: a PR its reviewer changed would otherwise
    drop out, and those are the ones the comparison is for. Its files are GitHub's, never the
    session's word: the PR's own list while it is still the head, else `files_of(commit)`. A
    workflow file among the head's files was added by a person, since she may not push one, so
    it counts as handed over even when the description no longer says so; the description
    itself is read as it stands today, so an edit after hand-over can still move `complete`.
    When no answers were stored for that commit in time, as after a push that followed the last
    review, `criteria` is empty and nothing is met.
    """
    if not records:
        return None
    commit = handed_over_commit(
        commits, handed_over_until, agent,
        {record['commit'] for record in records
         if handed_over_until is None or record['recorded_at'] <= handed_over_until})
    facts, stored_for_commit = handed_over_facts(records, commit, handed_over_until)
    if not facts:
        return {'judged_commit': None, 'is_head': False, 'reviews_stored_for_commit': 0,
                'criteria': {}, 'excluded_files': {}, 'qualifies': False}
    is_head = commit == commits[-1]['sha']
    files = head_files if is_head else files_of(commit)
    workflow_change_left = leaves_workflow_change(description) or any(
        name.startswith(('.github/workflows/', '.github/actions/')) for name in head_files)
    results = criteria(facts['answers'], files, workflow_change_left)
    return {'judged_commit': commit, 'is_head': is_head,
            'reviews_stored_for_commit': stored_for_commit, 'criteria': results,
            'excluded_files': excluded_files(files or []), 'qualifies': qualifies(results)}


def changed_files(files: List[Dict[str, Any]]) -> List[str]:
    """The paths a GitHub file list names, a renamed file under both its names."""
    return [name for file in files for name in (file['filename'], file.get('previous_filename'))
            if name]


def commit_files(repo: str, base: str, commit: str) -> Optional[List[str]]:
    """The files a commit changes against its merge base with the PR's base branch, or None when
    GitHub cannot say: it no longer has the commit or the base, it lists none (the base already
    holds the commit), or it lists only a part (a comparison holds at most 300)."""
    comparison = github_or_none(f'repos/{repo}/compare/{base}...{commit}')
    if not comparison or not 0 < len(comparison['files']) < 300:
        return None
    return changed_files(comparison['files'])


def build_ledger(repo: str, agent: str, since: datetime, now: datetime
                 ) -> Tuple[List[IssueOutcome], List[PullRequestOutcome],
                            List[ValidationVerdict]]:
    all_pull_requests = github_pages_until(
        f'repos/{repo}/pulls?state=all&sort=created&direction=desc', since)
    agent_pull_requests = [pr for pr in all_pull_requests if is_agent_work(pr, agent)]
    revert_pull_requests = [pr for pr in all_pull_requests if pr['title'].startswith('Revert ')]
    master_commits = github(
        f'repos/{repo}/commits?sha=master&since={since.isoformat()}')

    facts_paths = review_facts_paths(repo)
    opened_in_window = {pr['number'] for pr in agent_pull_requests}
    reverted = reverted_pull_request_numbers(
        revert_pull_requests, master_commits,
        lambda sha: [pr['number'] for pr in github_or_none(f'repos/{repo}/commits/{sha}/pulls')
                     or []])
    for number in sorted(reverted - opened_in_window):
        # A revert can name an issue, or a commit GitHub no longer has: those find no PR.
        older = github_or_none(f'repos/{repo}/pulls/{number}')
        if older and is_agent_work(older, agent):
            agent_pull_requests.append(older)

    pull_requests: List[PullRequestOutcome] = []
    for pr in agent_pull_requests:
        reverted_by, reverted_at = find_revert(pr, revert_pull_requests, master_commits) or (
            None, None)
        reviews = github(f'repos/{repo}/pulls/{pr["number"]}/reviews')
        rounds, human_reviews = review_rounds(reviews, agent)
        commits = github(f'repos/{repo}/pulls/{pr["number"]}/commits')
        records = stored_review_facts(repo, facts_paths.get(pr['number'], []))
        reaction, met = None, None
        if records:
            first_event = first_person_event(
                reviews, github(f'repos/{repo}/pulls/{pr["number"]}/comments'),
                github(f'repos/{repo}/issues/{pr["number"]}/comments'),
                # A branch reused from an earlier PR lists that PR's commits too.
                [commit for commit in commits
                 if commit['commit']['committer']['date'] >= pr['created_at']],
                agent, ended_at=pr['closed_at'])
            reaction = first_reaction(pr, first_event)
            met = criteria_met(
                records, first_event[0] if first_event else pr['closed_at'],
                commits,
                changed_files(github(f'repos/{repo}/pulls/{pr["number"]}/files')),
                pr.get('body'),
                lambda commit, base=pr['base']['ref']: commit_files(repo, base, commit),
                agent)
        days_to_merge = None
        if pr.get('merged_at'):
            elapsed = parse_time(pr['merged_at']) - parse_time(pr['created_at'])
            days_to_merge = round(elapsed.total_seconds() / 86400, 1)
        pull_requests.append(PullRequestOutcome(
            number=pr['number'], title=pr['title'], url=pr['html_url'],
            created_at=pr['created_at'],
            outcome=pull_request_outcome(pr, reverted_by, now),
            days_to_merge=days_to_merge, review_rounds=rounds, human_reviews=human_reviews,
            human_follow_up_commits=human_follow_up_commits(commits, agent),
            declared_level=declared_level(pr.get('body')),
            linked_issues=linked_issues(pr.get('body')), closed_at=pr['closed_at'],
            reverted_by=reverted_by, reverted_at=reverted_at,
            opened_before_window=pr['number'] not in opened_in_window,
            self_merge='self-merged' if SELF_MERGE_LABEL in {
                label['name'] for label in pr.get('labels') or []} else None,
            first_reaction=reaction, criteria_met=met))
    in_window = [pr for pr in pull_requests if not pr.opened_before_window]

    assigned = [issue for issue in github(
        f'repos/{repo}/issues?assignee={agent}&state=all&since={since.isoformat()}')
        if 'pull_request' not in issue]
    issues = {issue['number']: issue for issue in assigned}
    linked: Set[int] = {number for pr in in_window for number in pr.linked_issues}
    for number in linked - issues.keys():
        issue = github(f'repos/{repo}/issues/{number}')
        if 'pull_request' not in issue:
            issues[number] = issue

    found = would_merge(issues.values())
    for pr in pull_requests:
        if pr.number in found and not pr.self_merge:
            pr.self_merge = 'would merge'

    outcomes: List[IssueOutcome] = []
    for number, issue in sorted(issues.items()):
        prs = [pr for pr in in_window if number in pr.linked_issues]
        outcomes.append(IssueOutcome(
            number=number, title=issue['title'], issue_type=issue_type(issue['labels']),
            pull_requests=[pr.number for pr in prs],
            outcome=issue_outcome([pr.outcome for pr in prs], issue['state'])))

    # The sweep starts a validation round only on an issue assigned to her, and recording the round
    # updates it, so the issues above hold every round unless she was unassigned since. All
    # comments are read, since a verdict in the window can answer an older start.
    verdicts: List[ValidationVerdict] = []
    for number, issue in sorted(issues.items()):
        if not any(isinstance(start, Round) and start.validates is not None
                   for start in record_in(issue['body']) or []):
            continue
        # Read again right before the events: the sweep claims before it records, so every round
        # in the record then has its claim in the events.
        starts = [start for start in record_in(github(f'repos/{repo}/issues/{number}')['body'])
                  or [] if isinstance(start, Round)]
        comments = github(f'repos/{repo}/issues/{number}/comments')
        events = github(f'repos/{repo}/issues/{number}/events')
        verdicts.extend(validation_rounds(number, starts, comments, events, agent, since))
    known = {pr['number']: pr for pr in all_pull_requests}
    for verdict in verdicts:
        if verdict.pull_request not in known:
            known[verdict.pull_request] = github(f'repos/{repo}/pulls/{verdict.pull_request}')
        verdict.declared_level = declared_level(known[verdict.pull_request].get('body'))
    return outcomes, pull_requests, verdicts


# ── Report ───────────────────────────────────────────────────────────────────────────────────

def _criteria_text(met: Dict[str, Any]) -> str:
    if not met['criteria']:
        return 'the commit handed over has no stored answers'
    if met['qualifies']:
        return 'all met'
    return 'not met: ' + ', '.join(
        f'{name} {result}' for name, result in met['criteria'].items() if result != HOLDS)


def print_report(since: datetime, agent: str, issues: List[IssueOutcome],
                 pull_requests: List[PullRequestOutcome], verdicts: List[ValidationVerdict],
                 summary: Dict[str, Any]):
    print(f'Alice outcome ledger: {agent}, issues and PRs since {since.date()}')
    decided = summary['decided_issues']
    merged = summary['issues_ending_in_merged_pr']
    share = f'{merged / decided:.0%}' if decided else 'n/a'
    print(f'Issues: {summary["issues"]} ({decided} decided); ending in a merged PR: '
          f'{merged}/{decided} ({share})')
    print('Merge rate by issue type (decided issues):')
    for name, counts in summary['merge_rate_by_issue_type'].items():
        print(f'  {name}: {counts["merged"]}/{counts["decided"]}')
    print(f'PRs by outcome: {summary["pull_requests_by_outcome"]}; '
          f'median days to merge: {summary["median_days_to_merge"]}')
    print('PR outcomes by declared risk level:')
    for level, counts in summary['outcomes_by_declared_level'].items():
        print(f'  {level}: {counts}')
    if summary['self_merge']:
        print('PRs that qualified under Judy\'s rules (scripts/alice/judy.py):')
        for mark, counts in summary['self_merge'].items():
            print(f'  {mark}: {counts}')
    met = summary['criteria_met']
    print(f'Criteria of D53, by the review answers stored at hand-over: '
          f'{met["judged_at_hand_over"]} PRs judged ({met["with_stored_answers"]} with stored '
          f'answers); '
          f'{len(met["qualifying"])} meet all six: first reaction '
          f'{met["qualifying_by_first_reaction"]}, outcome {met["qualifying_by_outcome"]}, '
          f'{met["qualifying_with_human_follow_up_commits"]} with a person\'s follow-up commits; '
          f'criteria not held: {met["not_held_by_criterion"]}')
    print('\nPRs:')
    for pr in pull_requests:
        level_text = pr.declared_level.level or 'undeclared'
        print(f'  #{pr.number} {pr.outcome}'
              + (f' by {pr.reverted_by}' if pr.reverted_by else '')
              + (' · opened before the window' if pr.opened_before_window else '')
              + (f' · {pr.self_merge}' if pr.self_merge else '')
              + f' · level {level_text} · {pr.review_rounds} review rounds'
              f' · {pr.human_reviews} human reviews'
              f' · {pr.human_follow_up_commits} human follow-up commits'
              + (f' · merged in {pr.days_to_merge} d' if pr.days_to_merge is not None else '')
              + (f' · first reaction {pr.first_reaction or "none yet"}'
                 f' · criteria {_criteria_text(pr.criteria_met)}' if pr.criteria_met else '')
              + f' · issues {pr.linked_issues or "none"} · {pr.title}')
    print('\nIssues:')
    for issue in issues:
        print(f'  #{issue.number} {issue.outcome} · {issue.issue_type or "no type"}'
              f' · PRs {issue.pull_requests or "none"} · {issue.title}')
    print('\nPost-release validation rounds:')
    for verdict in verdicts:
        print(f'  #{verdict.pull_request} on issue #{verdict.issue} · {verdict.verdict}'
              f' · level {verdict.declared_level.level or "undeclared"}'
              f' · started {verdict.started_at}'
              + (f' · stopped {verdict.ended_at}' if verdict.ended_at else '')
              + (f' · posted {verdict.posted_at} · {verdict.comment_url}'
                 f' · {verdict.first_line}' if verdict.posted_at else ''))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--since', required=True, type=datetime.fromisoformat,
                        help='Count issues updated and PRs opened from this date (YYYY-MM-DD).')
    parser.add_argument('--agent', default=AGENT, help='The PR author and issue assignee.')
    parser.add_argument('--repo', default=REPO)
    parser.add_argument('--json', action='store_true')
    arguments = parser.parse_args()
    since = arguments.since.replace(tzinfo=arguments.since.tzinfo or timezone.utc)
    now = datetime.now(timezone.utc)
    issues, pull_requests, verdicts = build_ledger(arguments.repo, arguments.agent, since, now)
    summary = summarize(issues, pull_requests)
    if arguments.json:
        json.dump({'since': since.isoformat(), 'agent': arguments.agent, 'summary': summary,
                   'pull_requests': [asdict(pr) for pr in pull_requests],
                   'issues': [asdict(issue) for issue in issues],
                   'verdicts': [asdict(verdict) for verdict in verdicts]}, sys.stdout, indent=2)
        print()
    else:
        print_report(since, arguments.agent, issues, pull_requests, verdicts, summary)


if __name__ == '__main__':
    main()
