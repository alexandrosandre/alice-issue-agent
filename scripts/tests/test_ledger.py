"""Tests for ledger.py: how an agent PR and its issue are classified."""
import subprocess
import sys
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'alice' / 'ledger.py'
_spec = spec_from_file_location('ledger', _SCRIPT_PATH)
ledger = module_from_spec(_spec)
_spec.loader.exec_module(ledger)

AGENT = 'alice-bot'
NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
ALICE = {'login': AGENT, 'type': 'User'}
ANA = {'login': 'ana', 'type': 'User'}
REVIEW_BOT = {'login': 'bob-reviewer[bot]', 'type': 'Bot'}


def _pull_request(number=10, title='[backend] Fix the thing', merged_at='2026-11-02T10:00:00Z',
                  state='closed', created_at='2026-11-01T10:00:00Z', merge_commit_sha='abc1234def'):
    return {'number': number, 'title': title, 'merged_at': merged_at, 'state': state,
            'created_at': created_at, 'merge_commit_sha': merge_commit_sha, 'body': ''}


@pytest.mark.parametrize('body, expected', [
    ('**Risk 3 of 4 (Elevated)** — to judge: the new control\n\n## Risk\n\n'
     '**Risk 3 of 4 (Elevated)**, set by What users see.\n\n## What', 'Elevated'),
    ('## Risk\nSix answers, no level written.', None),
    ('## What\nNothing declared.', None),
])
def test_declared_level(body, expected):
    """The Risk section's "Risk n of 4" title is the declared level; a PR without one declares
    none."""
    assert ledger.declared_level(body).level == expected


def test_linked_issues():
    """Fixes, Closes, Resolves and Part of link an issue when a line declares it, list markers
    and bold included; a bare mention, or the words inside a sentence, do not."""
    body = ('Fixes #12\nPart of #34\ncloses: #56\n- **Resolves #90**\nSee #78 for context.\n'
            '- This does not fix #91; a follow-up.\n- Negation is tracked as part of #92.')

    assert ledger.linked_issues(body) == [12, 34, 56, 90]


def test_review_rounds():
    """A round is a head commit someone else reviewed, bots included; the agent's own reviews
    and people's reviews are told apart."""
    reviews = [
        {'user': REVIEW_BOT, 'commit_id': 'a'},
        {'user': ANA, 'commit_id': 'a'},
        {'user': REVIEW_BOT, 'commit_id': 'b'},
        {'user': ALICE, 'commit_id': 'c'},
    ]

    assert ledger.review_rounds(reviews, AGENT) == (2, 1)


def test_human_follow_up_commits():
    """Only a person's own commits count: not the agent's, not a bot's, not a merge of master,
    and not a commit GitHub could not tie to an account."""
    commits = [
        {'author': ALICE, 'parents': [{}]},
        {'author': ANA, 'parents': [{}]},
        {'author': ANA, 'parents': [{}, {}]},
        {'author': {'login': 'dependabot[bot]', 'type': 'Bot'}, 'parents': [{}]},
        {'author': None, 'parents': [{}]},
    ]

    assert ledger.human_follow_up_commits(commits, AGENT) == 1


def test_find_revert_by_revert_pull_request():
    """GitHub's revert button opens a PR whose body says `Reverts owner/repo#n`."""
    revert = {'number': 20, 'title': 'Revert "something else"',
              'body': 'Reverts example-org/monorepo#10', 'merged_at': '2026-11-10T00:00:00Z'}

    assert ledger.find_revert(_pull_request(), [revert], []) == ('#20', revert['merged_at'])


def test_find_revert_by_title():
    """A revert PR with no body still names the original by its title."""
    revert = {'number': 21, 'title': 'Revert "[backend] Fix the thing"', 'body': None,
              'merged_at': '2026-11-03T00:00:00Z'}

    assert ledger.find_revert(_pull_request(), [revert], []) == ('#21', revert['merged_at'])


def test_find_revert_by_master_commit():
    """A revert pushed straight to master names the merge commit it reverts."""
    commit = {'sha': 'fedcba9876543210', 'commit': {
        'message': 'Revert "[backend] Fix the thing (#10)"\n\nThis reverts commit abc1234.',
        'committer': {'date': '2026-11-05T00:00:00Z'}}}

    assert ledger.find_revert(_pull_request(), [], [commit]) == (
        'fedcba9876', commit['commit']['committer']['date'])


def test_reverted_pull_request_numbers():
    """A revert in the window names the PR it undid however old it is, through the revert
    button's body, a squash title's `(#n)`, or the PR GitHub links to a reverted master commit,
    so a late revert of an older PR is not missed."""
    button = {'number': 30, 'title': 'Revert "something"', 'merged_at': '2026-11-20T00:00:00Z',
              'body': 'Reverts example-org/monorepo#41'}
    squash_title = {'number': 31, 'title': 'Revert "[backend] Fix the thing (#42)"', 'body': '',
                    'merged_at': '2026-11-21T00:00:00Z'}
    unmerged = {'number': 32, 'title': 'Revert "x (#43)"', 'body': '', 'merged_at': None}
    commit = {'sha': 'fedcba98', 'commit': {'message': 'Revert "y"\n\nThis reverts commit abc1234.',
                                             'committer': {'date': '2026-11-22T00:00:00Z'}}}

    numbers = ledger.reverted_pull_request_numbers(
        [button, squash_title, unmerged], [commit], lambda sha: [44] if sha == 'abc1234' else [])

    assert numbers == {41, 42, 44}


def test_find_revert_by_squash_title():
    """A revert of a squash merge keeps the merge's `(#n)` at the end of its title, which names
    the PR even when the title no longer matches it exactly."""
    revert = {'number': 22, 'title': 'Revert "[backend] Fix the thing (#10)"', 'body': '',
              'merged_at': '2026-11-04T00:00:00Z'}
    mention = {'number': 23, 'title': 'Revert "Port (#10) importer to v2"', 'body': '',
               'merged_at': '2026-11-04T00:00:00Z'}

    assert ledger.find_revert(_pull_request(), [revert], []) == ('#22', revert['merged_at'])
    assert ledger.find_revert(_pull_request(), [mention], []) is None


def test_summarize_leaves_out_prs_opened_before_the_window():
    """A PR listed only because a revert in the window undid it was counted by an earlier run."""
    def outcome(number, older):
        return ledger.PullRequestOutcome(
            number=number, title='t', url='u', created_at='2026-11-01T00:00:00Z',
            outcome='reverted' if older else 'merged', days_to_merge=1.0, review_rounds=1,
            human_reviews=1, human_follow_up_commits=0,
            declared_level=ledger.DeclaredLevel(level=None),
            linked_issues=[], opened_before_window=older)

    summary = ledger.summarize([], [outcome(1, older=False), outcome(2, older=True)])

    assert summary['pull_requests_by_outcome'] == {'merged': 1}


def test_find_revert_ignores_late_and_unmerged_reverts():
    """A revert merged after the 30-day window, or never merged, does not count."""
    late = {'number': 22, 'title': 'Revert "x"', 'body': 'Reverts example-org/monorepo#10',
            'merged_at': '2026-12-20T00:00:00Z'}
    unmerged = {'number': 23, 'title': 'Revert "x"', 'body': 'Reverts example-org/monorepo#10',
                'merged_at': None}

    assert ledger.find_revert(_pull_request(), [late, unmerged], []) is None


@pytest.mark.parametrize('pull_request, reverted_by, expected', [
    (_pull_request(), None, 'merged'),
    (_pull_request(), '#20', 'reverted'),
    (_pull_request(merged_at=None), None, 'closed'),
    (_pull_request(merged_at=None, state='open', created_at='2026-11-20T00:00:00Z'), None,
     'pending'),
    (_pull_request(merged_at=None, state='open', created_at='2026-10-01T00:00:00Z'), None,
     'open'),
])
def test_pull_request_outcome(pull_request, reverted_by, expected):
    """An open PR is pending for its first 30 days and counts as open after them."""
    assert ledger.pull_request_outcome(pull_request, reverted_by, NOW) == expected


@pytest.mark.parametrize('outcomes, state, expected', [
    (['closed', 'merged'], 'closed', 'merged'),
    (['reverted', 'closed'], 'open', 'reverted'),
    (['closed', 'pending'], 'open', 'pending'),
    (['closed'], 'closed', 'closed'),
    ([], 'closed', 'no PR'),
    ([], 'open', 'pending'),
])
def test_issue_outcome(outcomes, state, expected):
    """A merge that held decides the issue; a closed issue without a PR ended in findings."""
    assert ledger.issue_outcome(outcomes, state) == expected


def test_issue_type_prefers_triage_order():
    """An issue with two type labels takes the first in triage's order; none gives None."""
    assert ledger.issue_type([{'name': 'Chore'}, {'name': 'Bug'}, {'name': 'P1'}]) == 'Bug'
    assert ledger.issue_type([{'name': 'Frontend'}]) is None


def test_summarize_counts_decided_issues_only():
    """Merge rates leave pending issues out and group by issue type."""
    issues = [
        ledger.IssueOutcome(1, 'a', 'Bug', [10], 'merged'),
        ledger.IssueOutcome(2, 'b', 'Bug', [11], 'closed'),
        ledger.IssueOutcome(3, 'c', 'Chore', [], 'no PR'),
        ledger.IssueOutcome(4, 'd', 'Bug', [12], 'pending'),
    ]

    summary = ledger.summarize(issues, [])

    assert summary['decided_issues'] == 3
    assert summary['issues_ending_in_merged_pr'] == 1
    assert summary['merge_rate_by_issue_type'] == {
        'Bug': {'merged': 1, 'decided': 2}, 'Chore': {'merged': 0, 'decided': 1}}


def test_the_learning_pass_own_pull_requests_are_not_her_work():
    """An Alice account opens the weekly learning PRs; they never count as her work, whether
    opened in the window or brought back by a revert."""
    issue_work = {'user': ALICE, 'head': {'ref': 'alice-41-fix-retry-loop'}}
    learning = {'user': ALICE, 'head': {'ref': 'alice-learn-from-outcomes-20261109'}}
    teammate = {'user': ANA, 'head': {'ref': 'fix-thing'}}
    assert ledger.is_agent_work(issue_work, AGENT)
    assert not ledger.is_agent_work(learning, AGENT)
    assert not ledger.is_agent_work(teammate, AGENT)


SINCE = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _comment(user, body, created_at, number=1):
    return {'user': user, 'body': body, 'created_at': created_at,
            'html_url': f'https://github.com/example-org/monorepo/issues/7#issuecomment-{number}'}


def _start(pull_request, created_at):
    """A round in the issue's record; `pull_request` None for one that validates nothing."""
    return ledger.Round(datetime.fromisoformat(created_at.replace('Z', '+00:00')),
                        'https://claude.ai/code/cse_1', validates=pull_request)


def _validation_rounds(items, events, since=SINCE):
    """validation_rounds on issue 7 for a list of rounds and comments in time order."""
    starts = [entry for entry in items if isinstance(entry, ledger.Round)]
    comments = [entry for entry in items if not isinstance(entry, ledger.Round)]
    return ledger.validation_rounds(7, starts, comments, events, AGENT, since)


@pytest.mark.parametrize('body, expected', [
    ('Working as intended: #100, shipped in v1.2.3.\n- Intent: ...', 'working as intended'),
    ('**Working, with follow-ups** — #100 in v1.2.3', 'working, with follow-ups'),
    ('@ana @bob Critical: alerts stopped for every account', 'critical'),
    ('@ana\n\nCritical: alerts stopped for every account', 'critical'),
    ('not running yet: the client library is not published', 'not running yet'),
    ('Here is the PR: #200. Risk 4 of 4 (High).', None),
    ('Some notes.\nWorking as intended', None),
    ('@ana @bob — Critical: x', 'critical'),
    ('@ana and @bob: Critical: x', 'critical'),
    ('- Critical: x', 'critical'),
    ('🔴 Critical: x', 'critical'),
    ('Critical-path note: nothing broke', None),
    ('Critical path note: nothing broke', None),
    ('Not running yet? Checking the release tag first.', None),
    ('Working, no follow-ups: #100', None),
    ('Working on it, with a follow-up PR next', None),
    ('Working as intended, with a follow-up: #100', None),
    ('**Working as intended**, with follow-ups', None),
    ('Working as intended: #100 in v1.2.3, no follow-ups.', None),
])
def test_verdict_line(body, expected):
    """The verdict is read from the first line with words, after any reviewer @mentions and
    emphasis, and counts only worded as the validation skill words it; a "Working as intended"
    line that mentions follow-ups is left for the learning pass to read."""
    verdict = ledger.verdict_line(body)

    assert (verdict[0] if verdict else None) == expected


def test_validation_rounds_pair_each_start_with_her_first_verdict():
    """Each sweep start is paired with her first verdict before the next sweep start: a person's
    comment or a later hand-over comment of hers is not the verdict, a round she never answered
    is listed as no verdict, a round answered before the window is left out, and one started
    before it but answered in it is kept."""
    comments = [
        _start(80, '2026-10-20T00:00:00Z'),
        _comment(ALICE, 'Working as intended: #80', '2026-10-20T02:00:00Z', number=1),
        _start(90, '2026-10-30T00:00:00Z'),
        _comment(ALICE, 'Working as intended: #90', '2026-11-02T02:00:00Z', number=2),
        _start(100, '2026-11-05T00:00:00Z'),
        _comment(ANA, 'Critical: I think it broke', '2026-11-05T01:00:00Z', number=3),
        _comment(ALICE, '@ana Critical: alerts stopped', '2026-11-05T02:00:00Z', number=4),
        _comment(ALICE, 'Working as intended after the fix', '2026-11-05T03:00:00Z', number=5),
        _start(110, '2026-11-08T00:00:00Z'),
        _start(None, '2026-11-09T00:00:00Z'),
        _comment(ALICE, 'Working as intended: #110', '2026-11-09T01:00:00Z', number=6),
    ]

    rounds = _validation_rounds(comments, [])

    assert [(r.pull_request, r.verdict, r.posted_at) for r in rounds] == [
        (90, 'working as intended', '2026-11-02T02:00:00Z'),
        (100, 'critical', '2026-11-05T02:00:00Z'), (110, 'no verdict', None)]
    assert rounds[1].first_line == 'Critical: alerts stopped'


def test_validation_rounds_carry_the_issue_reopen_and_close_events_of_each_round():
    """Her verdict's issue line is checked against what the issue did during that round: a
    close before the round and a close after the next start belong to other rounds, and an
    event by an account deleted since still counts."""
    comments = [
        _start(90, '2026-11-02T00:00:00Z'),
        _comment(ALICE, 'Critical: alerts stopped', '2026-11-02T02:00:00Z', number=1),
        _start(100, '2026-11-06T00:00:00Z'),
        _comment(ALICE, 'Working as intended: #100', '2026-11-06T02:00:00Z', number=2),
    ]
    events = [
        {'event': 'closed', 'actor': {'login': 'ana'}, 'created_at': '2026-11-01T00:00:00Z'},
        {'event': 'reopened', 'actor': {'login': 'alice-bot'},
         'created_at': '2026-11-02T01:00:00Z'},
        {'event': 'labeled', 'label': {'name': 'P1'}, 'actor': {'login': 'ana'},
         'created_at': '2026-11-02T01:30:00Z'},
        {'event': 'closed', 'actor': None, 'created_at': '2026-11-06T03:00:00Z'},
        {'event': 'closed', 'actor': {'login': 'ana'}, 'created_at': '2026-11-07T00:00:00Z'},
    ]

    rounds = _validation_rounds(comments, events)

    assert [r.issue_state_events for r in rounds] == [
        [{'event': 'reopened', 'actor': 'alice-bot', 'at': '2026-11-02T01:00:00Z'}],
        [{'event': 'closed', 'actor': 'a deleted account', 'at': '2026-11-06T03:00:00Z'},
         {'event': 'closed', 'actor': 'ana', 'at': '2026-11-07T00:00:00Z'}]]


def test_validation_rounds_list_a_stalled_round_and_its_continuation():
    """A stalled round that a person's request continued gets a second start for the same PR;
    each round is its own row, the stalled one without a verdict."""
    comments = [
        _start(100, '2026-11-05T00:00:00Z'),
        _start(100, '2026-11-07T00:00:00Z'),
        _comment(ALICE, 'Working, with follow-ups: #100', '2026-11-07T02:00:00Z', number=2),
    ]

    stall = [_claim('labeled', '2026-11-05T00:00:00Z'), _claim('unlabeled', '2026-11-06T00:10:00Z'),
             _claim('labeled', '2026-11-07T00:00:00Z'), _claim('unlabeled', '2026-11-07T03:00:00Z')]

    rounds = _validation_rounds(comments, stall)

    assert [(r.pull_request, r.verdict, r.ended_at) for r in rounds] == [
        (100, 'no verdict', '2026-11-06T00:10:00Z'), (100, 'working, with follow-ups', None)]


def test_the_verdicts_are_the_ones_the_validation_skill_names():
    """The ledger classes the verdicts alice-validate-after-release tells her to open with, each
    as the skill words it; a rewording there would file every round as no verdict."""
    skill = (Path(__file__).resolve().parents[2] / 'skills'
             / 'alice-validate-after-release' / 'SKILL.md').read_text()

    for key, verdict in ledger.VERDICTS.items():
        assert f'"{verdict}' in skill
        assert ledger.verdict_line(f'{verdict}: #100 in v1.2.3')[0] == key


def test_validation_rounds_mark_the_latest_round_running_while_the_issue_is_claimed():
    """While the issue carries alice-working, its latest round without a verdict is running, an
    earlier round stays no verdict, and a latest round with a verdict keeps it."""
    unanswered = [_start(90, '2026-11-03T00:00:00Z'), _start(100, '2026-11-05T00:00:00Z')]
    answered = unanswered + [_comment(ALICE, 'Working as intended: #100', '2026-11-05T02:00:00Z')]

    claimed = [_claim('labeled', '2026-11-05T00:00:00Z')]
    running = _validation_rounds(unanswered, claimed)
    finished = _validation_rounds(answered, claimed)

    assert [(r.pull_request, r.verdict) for r in running] == [(90, 'no verdict'), (100, 'running')]
    assert [(r.pull_request, r.verdict) for r in finished] == [
        (90, 'no verdict'), (100, 'working as intended')]


def test_validation_rounds_list_each_verdict_of_a_continued_round():
    """A continued round that posts a new verdict lists it next to the earlier one: a later
    Working does not hide a Critical, nor an earlier Critical a later verdict, and each falls in
    the window by its own date."""
    comments = [
        _start(100, '2026-10-25T00:00:00Z'),
        _comment(ALICE, '@ana Critical: alerts stopped', '2026-10-26T00:00:00Z', number=2),
        _start(100, '2026-11-03T00:00:00Z'),
        _comment(ALICE, 'Working, with follow-ups: #100', '2026-11-04T00:00:00Z', number=3),
    ]

    in_window = _validation_rounds(comments, [])
    october = datetime(2026, 10, 1, tzinfo=timezone.utc)
    all_rounds = _validation_rounds(comments, [], october)

    assert [(r.pull_request, r.verdict) for r in in_window] == [(100, 'working, with follow-ups')]
    assert [r.verdict for r in all_rounds] == ['critical', 'working, with follow-ups']


def test_validation_rounds_keep_a_continued_round_running_after_a_verdict():
    """A continued round of a PR that already has a verdict is listed on its own, running while
    the issue is claimed, so a stall in it shows later."""
    comments = [
        _start(100, '2026-11-03T00:00:00Z'),
        _comment(ALICE, 'Critical: alerts stopped', '2026-11-03T02:00:00Z', number=2),
        _start(100, '2026-11-06T00:00:00Z'),
    ]

    claimed = [_claim('labeled', '2026-11-06T00:00:00Z')]
    rounds = _validation_rounds(comments, claimed)

    assert [(r.pull_request, r.verdict) for r in rounds] == [(100, 'critical'), (100, 'running')]


def _claim(kind, created_at, label='alice-working'):
    return {'event': kind, 'label': {'name': label}, 'created_at': created_at}


def test_validation_rounds_stop_when_the_claim_comes_off():
    """A round without a verdict stops when alice-working first comes off the issue after its
    start (a stall mark, a hand-over without a readable verdict, or a person removing the claim),
    not at the next round's start; other labels' events do not count; and a round whose stop
    falls in the window is kept though it started before it."""
    comments = [_start(90, '2026-10-30T00:00:00Z'), _start(100, '2026-11-05T00:00:00Z'),
                _comment(ALICE, 'Done; see the notes above.', '2026-11-05T05:00:00Z')]
    events = [_claim('labeled', '2026-10-30T00:00:00Z'),
              _claim('unlabeled', '2026-11-01T00:00:00Z', label='alice-continue'),
              _claim('unlabeled', '2026-11-02T00:00:00Z'),
              _claim('labeled', '2026-11-05T00:00:00Z'),
              _claim('unlabeled', '2026-11-05T06:00:00Z')]

    rounds = _validation_rounds(comments, events)

    assert [(r.pull_request, r.verdict, r.ended_at) for r in rounds] == [
        (90, 'no verdict', '2026-11-02T00:00:00Z'), (100, 'no verdict', '2026-11-05T06:00:00Z')]


def test_validation_rounds_keep_the_latest_round_running_while_the_claim_is_back_on():
    """The latest round is running while alice-working was last added, even when someone took
    the label off and put it back during the round."""
    comments = [_start(100, '2026-11-05T00:00:00Z')]
    events = [_claim('labeled', '2026-11-05T00:00:00Z'),
              _claim('unlabeled', '2026-11-06T00:00:00Z'),
              _claim('labeled', '2026-11-06T00:01:00Z')]

    rounds = _validation_rounds(comments, events)

    assert [(r.pull_request, r.verdict, r.ended_at) for r in rounds] == [(100, 'running', None)]


def test_validation_rounds_stop_at_the_last_claim_removal_of_the_round():
    """A round whose claim was taken off and put back stops when it last came off, so a stall
    after the re-add is dated by that stall, not by the earlier removal."""
    comments = [_start(100, '2026-11-03T00:00:00Z')]
    events = [_claim('labeled', '2026-11-03T00:00:00Z'),
              _claim('unlabeled', '2026-11-04T00:00:00Z'),
              _claim('labeled', '2026-11-04T00:01:00Z'),
              _claim('unlabeled', '2026-11-12T00:00:00Z')]

    rounds = _validation_rounds(comments, events)

    assert [(r.verdict, r.ended_at) for r in rounds] == [('no verdict', '2026-11-12T00:00:00Z')]


def test_the_summary_counts_what_became_of_the_prs_that_qualified_under_judy():
    """A PR that qualified under Judy's rules counts under how: merged by Alice herself, or one
    she would have merged. One that merged on one review with no commit of a person is counted
    as one whose reviewer added nothing GitHub shows, and each criterion of D53 is counted
    where it did not hold, to show what a rule on it would have kept. A reviewer's
    first reaction counts only where a reviewer decided. A PR that did not qualify is left
    out."""
    def outcome(number, mark, human_reviews=1, human_commits=0, result='merged', reaction=None,
                answers=None):
        return ledger.PullRequestOutcome(
            number=number, title='t', url='u', created_at='2026-12-01T10:00:00Z',
            outcome=result, days_to_merge=1.0, review_rounds=2, human_reviews=human_reviews,
            human_follow_up_commits=human_commits,
            declared_level=ledger.DeclaredLevel('Low'), linked_issues=[1],
            self_merge=mark, first_reaction=reaction,
            criteria_met={'criteria': answers, 'qualifies': False} if answers else None)
    quiet = 'merged on at most one review, no commit of a person'
    summary = ledger.summarize([], [
        outcome(1, 'would merge', reaction='straight',
                answers={'paths': 'holds', 'complete': 'fails', 'sensitive': 'unknown'}),
        outcome(2, 'would merge', human_reviews=3, reaction='reacted',
                answers={'paths': 'holds', 'complete': 'fails'}),
        outcome(3, 'would merge', result='closed'),
        outcome(4, 'self-merged', human_reviews=0, reaction='straight'),
        outcome(5, None),
    ])
    assert summary['self_merge'] == {
        'self-merged': {'merged': 1, quiet: 1},
        'would merge': {'merged': 2, quiet: 1, 'closed': 1, 'first reaction straight': 1,
                        'first reaction reacted': 1, 'criterion of D53 not held: complete': 2,
                        'criterion of D53 not held: sensitive': 1},
    }


def test_the_prs_she_would_have_merged_are_read_from_their_issues_hidden_records():
    """The sweep writes Judy's findings to the issue, where no reviewer of the PR sees them:
    only a `would-merge` names a PR she would have merged, not the notice before it, and an
    issue with rounds alone, or with no record, names none."""
    at = datetime(2026, 12, 11, 10, tzinfo=timezone.utc)
    rounds = sys.modules['rounds']  # as ledger.py imported it

    def issue(*entries):
        return {'body': rounds.with_record('Fix it.', list(entries)) if entries else 'Fix.'}
    issues = [
        issue(rounds.Round(at, None), rounds.Finding(at, 'notice', 20, 'ab' * 20),
              rounds.Finding(at, 'would-merge', 20, 'ab' * 20)),
        issue(rounds.Finding(at, 'notice', 21, 'cd' * 20)),
        issue(rounds.Round(at, None, validates=19)),
        issue(),
    ]
    assert ledger.would_merge(issues) == {20}


def _stored(commit, recorded_at='2026-12-11T10:00:00Z', **overrides):
    harmless = {'users_see': 'nothing', 'production_data': 'none', 'undo': 'revert_restores',
                'reach': 'none', 'noise': 'no', 'sensitive_ground': 'none',
                'team_tooling': 'none', 'left_to_person': 'nothing'}
    return {'commit': commit, 'recorded_at': recorded_at,
            'answers': {key: {'answer': answer, 'reason': 'why'}
                        for key, answer in {**harmless, **overrides}.items()}}


def _commit(sha, when, author=None):
    return {'sha': sha, 'author': author or ALICE, 'commit': {'committer': {'date': when}}}


HANDED_OVER = _commit('aaa', '2026-12-11T09:00:00Z')
REVIEWERS_FIX = _commit('bbb', '2026-12-11T13:00:00Z', author=ANA)
HER_LATER_PUSH = _commit('bbb', '2026-12-11T13:00:00Z')


def _met(records, until=None, commits=(HANDED_OVER,), head_files=('backend/x.py',), description='',
         files_of=lambda commit: ['backend/x.py']):
    return ledger.criteria_met(records, until, list(commits), list(head_files), description,
                               files_of, AGENT)


def test_criteria_met_is_none_without_stored_answers():
    """A PR whose review answers were never stored has no criteria result."""
    assert _met([]) is None


def test_criteria_met_reads_the_pull_request_s_files_while_the_judged_commit_is_the_head():
    """For a head that was judged, the PR's own file list decides the paths: a harmless change
    qualifies, and the same answers with a deploy file do not."""
    assert _met([_stored('aaa')])['qualifies']
    with_deploy = _met([_stored('aaa')], head_files=['backend/x.py', 'deploy/production.yaml'])
    assert not with_deploy['qualifies']
    assert with_deploy['excluded_files'] == {'deploy/production.yaml': 'deploy and infrastructure'}


def test_criteria_met_judges_the_commit_handed_over_when_the_reviewer_changed_the_pr():
    """A PR handed over at a qualifying commit still qualifies after its reviewer pushed a fix:
    it is the case the comparison is for. Its files are then that commit's, as GitHub lists
    them, not the head's."""
    met = _met([_stored('aaa')], until=REVIEWERS_FIX['commit']['committer']['date'],
               commits=[HANDED_OVER, REVIEWERS_FIX],
               head_files=['backend/x.py', 'deploy/production.yaml'])
    assert (met['judged_commit'], met['is_head'], met['qualifies']) == ('aaa', False, True)


def test_criteria_met_a_push_after_the_last_review_leaves_the_hand_over_unjudged():
    """When she pushed again after the review and before anyone looked, the commit handed over
    has no answers, so nothing is met, whatever the earlier commit's answers said."""
    met = _met([_stored('aaa')], until='2026-12-11T15:00:00Z',
               commits=[HANDED_OVER, HER_LATER_PUSH])
    assert (met['criteria'], met['qualifies'], met['judged_commit']) == ({}, False, None)


def test_criteria_met_a_handed_over_commit_whose_files_cannot_be_listed_does_not_qualify():
    """When GitHub lists only a part of the judged commit's files, the paths are unknown."""
    met = _met([_stored('aaa')], until='2026-12-11T12:00:00Z',
               commits=[HANDED_OVER, REVIEWERS_FIX], files_of=lambda commit: None)
    assert (met['criteria']['paths'], met['qualifies']) == ('unknown', False)


def test_criteria_met_a_workflow_file_a_person_added_counts_as_handed_over():
    """She may not push workflow files, so one among the PR's final files was a person's work:
    the commit she handed over was not complete, even after the description stopped saying
    so."""
    met = _met([_stored('aaa')], until='2026-12-11T12:00:00Z',
               commits=[HANDED_OVER, REVIEWERS_FIX],
               head_files=['backend/x.py', '.github/workflows/tests.yml'], description='')
    assert (met['criteria']['complete'], met['qualifies']) == ('fails', False)


def test_criteria_met_a_workflow_patch_in_the_description_fails_complete():
    """A description that hands a workflow patch to a person fails complete whatever the
    reviewer answered."""
    met = _met([_stored('aaa')],
               description='```diff\n--- a/.github/workflows/tests.yml\n```\n')
    assert met['criteria']['complete'] == 'fails'


def test_criteria_met_nothing_is_met_when_a_person_acted_before_any_answers_were_stored():
    """Answers stored only in a later round judged a commit a person had already seen."""
    met = _met([_stored('aaa', recorded_at='2026-12-12T10:00:00Z')],
               until='2026-12-11T12:00:00Z')
    assert (met['criteria'], met['qualifies'], met['judged_commit']) == ({}, False, None)


@pytest.mark.parametrize('comparison', [
    # At GitHub's limit some files may be missing; none listed means master already holds the
    # commit; no answer means GitHub no longer has the commit or the base.
    {'files': [{'filename': f'backend/{number}.py'} for number in range(300)]}, {'files': []}, None,
])
def test_commit_files_are_unknown_when_github_cannot_list_them(monkeypatch, comparison):
    """A comparison that cannot be trusted to hold every file gives no list, so the paths read
    unknown instead of passing, and one PR's bad record does not stop the ledger."""
    monkeypatch.setattr(ledger, 'github_or_none', lambda path: comparison)
    assert ledger.commit_files('o/r', 'master', 'aaa') is None


def test_commit_files_name_a_renamed_file_under_both_names(monkeypatch):
    """A file moved out of an excluded area is still listed under the path it left."""
    monkeypatch.setattr(ledger, 'github_or_none', lambda path: {'files': [
        {'filename': 'backend/new.py', 'previous_filename': 'deploy/old.py'}]})
    assert ledger.commit_files('o/r', 'master', 'aaa') == ['backend/new.py', 'deploy/old.py']


def test_review_facts_paths_groups_the_stored_answers_by_pull_request(monkeypatch):
    """The evidence branch's listing gives each PR its stored answers and nothing else: not its
    screenshots, an issue's folder or a file outside a commit folder."""
    sha = 'a' * 40
    tree = [{'path': f'pr-7/{sha}/review-facts-20261211T100000Z.json', 'type': 'blob'},
            {'path': f'pr-7/{sha}/home.png', 'type': 'blob'},
            {'path': f'pr-7/{sha}', 'type': 'tree'},
            {'path': f'issue-9/{sha}/review-facts-20261211T100000Z.json', 'type': 'blob'},
            {'path': 'pr-8/review-facts-20261211T100000Z.json', 'type': 'blob'}]
    monkeypatch.setattr(ledger, 'github', lambda path: {'tree': tree, 'truncated': False})

    assert ledger.review_facts_paths('o/r') == {
        7: [f'pr-7/{sha}/review-facts-20261211T100000Z.json']}


def test_a_missing_evidence_branch_holds_no_answers_and_another_failure_is_raised(monkeypatch):
    """Before the first stored evidence the branch does not exist, and the ledger is still
    written; an outage must not read as "no answers"."""
    def failing(message):
        def github(_path):
            raise subprocess.CalledProcessError(1, 'gh', stderr=message)
        return github

    monkeypatch.setattr(ledger, 'github', failing('gh: Not Found (HTTP 404)'))
    assert ledger.review_facts_paths('o/r') == {}
    monkeypatch.setattr(ledger, 'github', failing('gh: Bad Gateway (HTTP 502)'))
    with pytest.raises(subprocess.CalledProcessError):
        ledger.review_facts_paths('o/r')


def test_summarize_counts_the_qualifying_prs_by_what_became_of_them():
    """The summary names the PRs meeting every criterion, what people first did with them and
    how they ended, and counts the criteria the others did not hold."""
    def outcome(number, records, reaction, result, commits=0, acted_at=None):
        return ledger.PullRequestOutcome(
            number=number, title='t', url='u', created_at='2026-12-01T00:00:00Z', outcome=result,
            days_to_merge=None, review_rounds=1, human_reviews=1,
            human_follow_up_commits=commits,
            declared_level=ledger.DeclaredLevel(level='Low'),
            linked_issues=[], first_reaction=reaction,
            criteria_met=_met(records, until=acted_at))

    summary = ledger.summarize([], [
        outcome(1, [_stored('aaa')], 'straight', 'merged'),
        outcome(2, [_stored('aaa')], 'reacted', 'merged', commits=2),
        outcome(3, [_stored('aaa', undo='leaves_behind', noise='yes')], 'reacted', 'merged'),
        outcome(4, [_stored('aaa')], 'reacted', 'merged', acted_at='2026-12-11T08:00:00Z'),
        outcome(5, [], 'straight', 'merged'),
    ])['criteria_met']

    assert summary == {
        'with_stored_answers': 4, 'judged_at_hand_over': 3, 'qualifying': [1, 2],
        'qualifying_by_first_reaction': {'straight': 1, 'reacted': 1},
        'qualifying_by_outcome': {'merged': 2},
        'qualifying_with_human_follow_up_commits': 1,
        'not_held_by_criterion': {'undo': 1, 'told': 1}}
