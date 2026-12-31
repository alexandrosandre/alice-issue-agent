"""Tests for review_facts.py: which paths are excluded, how the review's answers settle each
criterion of D53, which stored answers count for a head commit, and how a reviewer's first
reaction is read."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'alice' / 'review_facts.py'
_spec = spec_from_file_location('review_facts', _SCRIPT_PATH)
review_facts = module_from_spec(_spec)
_spec.loader.exec_module(review_facts)

AGENT = 'alice-bot'
ALICE = {'login': AGENT, 'type': 'User'}
ANA = {'login': 'ana', 'type': 'User'}
REVIEW_BOT = {'login': 'bob-reviewer[bot]', 'type': 'Bot'}
MERGED = {'merged_at': '2026-12-02T10:00:00Z', 'state': 'closed'}
OPEN = {'merged_at': None, 'state': 'open'}
ABANDONED = {'merged_at': None, 'state': 'closed'}
HARMLESS = {'users_see': 'nothing', 'production_data': 'none', 'undo': 'revert_restores',
            'reach': 'none', 'noise': 'no', 'sensitive_ground': 'none', 'team_tooling': 'none',
            'left_to_person': 'nothing'}
ALLOWED_FILES = ['backend/handlers.py', 'frontend/src/App.tsx']


def _answers(**overrides):
    return {key: {'answer': answer, 'reason': f'reason for {key}'}
            for key, answer in {**HARMLESS, **overrides}.items()}


def _criteria(files=None, workflow_change_left=False, **overrides):
    return review_facts.criteria(_answers(**overrides), files or ALLOWED_FILES,
                                 workflow_change_left)


@pytest.mark.parametrize('path, area', [
    ('deploy/production.yaml', 'deploy and infrastructure'),
    ('infra/network.tf', 'deploy and infrastructure'),
    ('backend/Dockerfile', 'deploy and infrastructure'),
    ('backend/Dockerfile.worker', 'deploy and infrastructure'),
    ('.github/workflows/backend.yml', 'deploy and infrastructure'),
    ('backend/AGENTS.md', 'agent rules and permissions'),
    ('CLAUDE.md', 'agent rules and permissions'),
    ('CLAUDE.local.md', 'agent rules and permissions'),
    ('GEMINI.md', 'agent rules and permissions'),
    ('.cursorrules', 'agent rules and permissions'),
    ('.claude/settings.json', 'agent rules and permissions'),
    ('.cursor/hooks.json', 'agent rules and permissions'),
    ('.mcp.json', 'agent rules and permissions'),
    ('tests/.mcp.json', 'agent rules and permissions'),
    ('skills/team/.claude-plugin/plugin.json', 'agent rules and permissions'),
    ('backend/.claude/skills/code-review/SKILL.md', 'agent rules and permissions'),
    ('scripts/alice/sweep.py', 'the merge route'),
    ('scripts/github/rest.py', 'the merge route'),
    ('scripts/bob/review.py', 'the merge route'),
    ('routines/alice/PROMPT.md', 'the merge route'),
    ('skills/alice-assess-risk/references/reviewer-prompt.md', 'the merge route'),
    ('.agents/skills/alice/SKILL.md', 'the merge route'),
    ('skills/ship-it/SKILL.md', 'the merge route'),
    ('skills/lgtm/SKILL.md', 'the merge route'),
    ('skills/afk/SKILL.md', 'the merge route'),
    # A rule file or a workflow is never a test, whatever its folder or name.
    ('backend/tests/AGENTS.md', 'agent rules and permissions'),
    ('.github/workflows/test/x.yml', 'deploy and infrastructure'),
])
def test_excluded_files_names_the_area(path, area):
    """A file in an excluded area is named with its area."""
    assert review_facts.excluded_files([path]) == {path: area}


def test_excluded_files_lets_the_rest_through():
    """Product code, dependency files, docs and the skills outside the merge route are not
    excluded, and neither is a test file wherever it lives."""
    files = ['backend/handlers.py', 'frontend/src/App.tsx', 'clients/js/src/main.ts',
             'pyproject.toml', 'docs/architecture.md', 'skills/design/SKILL.md',
             'scripts/tests/test_ledger.py', 'deploy/test_release.py',
             'frontend/tests/reports.test.ts']
    assert not review_facts.excluded_files(files)


def test_criteria_all_hold_for_a_harmless_change_on_allowed_paths():
    """A change the reviewer found harmless on every question, on allowed paths, qualifies."""
    results = _criteria()
    assert set(results.values()) == {'holds'}
    assert review_facts.qualifies(results)


@pytest.mark.parametrize('override, criterion', [
    ({'left_to_person': 'person_step'}, 'complete'),
    ({'undo': 'leaves_behind'}, 'undo'),
    ({'production_data': 'schema'}, 'schema'),
    ({'noise': 'yes'}, 'told'),
    ({'sensitive_ground': 'authentication'}, 'sensitive'),
    ({'sensitive_ground': 'billing'}, 'sensitive'),
    ({'sensitive_ground': 'data_isolation'}, 'sensitive'),
])
def test_criteria_one_answer_fails_its_criterion_alone(override, criterion):
    """Each harmful answer fails the criterion it belongs to and no other, and the change no
    longer qualifies."""
    results = _criteria(**override)
    assert {name for name, result in results.items() if result != 'holds'} == {criterion}
    assert results[criterion] == 'fails'
    assert not review_facts.qualifies(results)


@pytest.mark.parametrize('override', [
    {'production_data': 'written'}, {'production_data': 'read'},
    {'sensitive_ground': 'ingestion'}, {'sensitive_ground': 'public_clients'},
    {'production_data': ['read', 'written']}, {'users_see': 'data'}, {'reach': 'all_accounts'},
    {'team_tooling': 'delivery'},
])
def test_criteria_ignore_what_d53_does_not_ask(override):
    """Answers that raise the risk level without touching a criterion leave the change
    qualifying: writing data, ingestion or the public clients as sensitive ground, the data shown,
    the reach and the team's tooling."""
    assert review_facts.qualifies(_criteria(**override))


@pytest.mark.parametrize('override, criterion', [
    ({'undo': ['revert_restores', 'leaves_behind']}, 'undo'),
    ({'production_data': ['written', 'schema']}, 'schema'),
    ({'sensitive_ground': ['none', 'data_isolation']}, 'sensitive'),
])
def test_criteria_an_unsettled_answer_is_unknown(override, criterion):
    """An answer left open between a harmless option and a harmful one is unknown, which does
    not qualify."""
    results = _criteria(**override)
    assert results[criterion] == 'unknown'
    assert not review_facts.qualifies(results)


def test_criteria_answers_from_before_the_question_existed_are_unknown():
    """Stored answers without Left to a person leave that criterion unknown."""
    answers = _answers()
    del answers['left_to_person']
    assert review_facts.criteria(answers, ALLOWED_FILES, False)['complete'] == 'unknown'


def test_criteria_an_excluded_path_fails_paths():
    """One file in an excluded area fails the paths criterion."""
    results = _criteria(files=ALLOWED_FILES + ['deploy/release.sh'])
    assert results['paths'] == 'fails'
    assert not review_facts.qualifies(results)


@pytest.mark.parametrize('description', [
    'Apply this:\n\n```diff\n--- a/.github/workflows/tests.yml\n+++ b/x\n```\n',
    '**Before merge**\n- [ ] Run `sed -i s/a/b/ .github/workflows/backend.yml`, then push.\n',
    '### Before merging\r\n\r\n- [ ] Add the suite to .github/workflows/backend.yml.\r\n',
])
def test_a_description_with_a_workflow_patch_or_step_hands_a_workflow_change_over(description):
    """A patch to a workflow file in the description, or a checklist item that edits one, is left
    to a person."""
    assert review_facts.leaves_workflow_change(description)


def test_naming_a_workflow_in_prose_hands_over_nothing():
    """A description that only mentions a workflow file hands nothing over."""
    description = ('CI runs these in `.github/workflows/tests.yml`.\n\n**Before merge**\n'
                   '- [ ] Merge order with #12.\n\n```bash\npytest scripts/tests\n```\n')
    assert not review_facts.leaves_workflow_change(description)


def test_criteria_a_workflow_change_left_to_a_person_fails_complete():
    """A workflow change handed to a person fails complete whatever the reviewer, who never sees
    the description, answered."""
    assert _criteria(workflow_change_left=True)['complete'] == 'fails'


def test_criteria_files_that_could_not_be_listed_leave_paths_unknown():
    """Without the commit's file list the paths criterion is unknown, which does not qualify."""
    results = review_facts.criteria(_answers(), None, False)
    assert results['paths'] == 'unknown'
    assert not review_facts.qualifies(results)


RECORDS = [{'commit': 'aaa', 'recorded_at': '2026-12-11T10:00:00Z', 'answers': 1},
           {'commit': 'bbb', 'recorded_at': '2026-12-11T12:00:00Z', 'answers': 2},
           {'commit': 'bbb', 'recorded_at': '2026-12-11T11:00:00Z', 'answers': 3},
           {'commit': 'bbb', 'recorded_at': '2026-12-12T09:00:00Z', 'answers': 4}]


def _pushed(sha, when, author=None, parents=1):
    return {'sha': sha, 'author': author or ALICE, 'parents': [{}] * parents,
            'commit': {'committer': {'date': when}}}


COMMITS = [_pushed('aaa', '2026-12-11T09:00:00Z'), _pushed('bbb', '2026-12-11T10:30:00Z'),
           _pushed('ccc', '2026-12-12T08:00:00Z')]


@pytest.mark.parametrize('until, expected', [
    ('2026-12-11T15:00:00Z', 'bbb'), ('2026-12-11T09:30:00Z', 'aaa'), (None, 'ccc'),
    ('2026-12-10T00:00:00Z', None),
])
def test_handed_over_commit_is_the_last_one_before_a_person_acted(until, expected):
    """The commit handed over is the PR's last by the time a person first acted, the head while
    nobody has, and none when a person acted before any commit."""
    assert review_facts.handed_over_commit(COMMITS, until, AGENT, set()) == expected


def test_handed_over_commit_is_hers_when_the_reviewer_s_first_act_is_a_fix():
    """A reviewer whose first act is a commit of their own was handed the commit before it: the
    cutoff is that fix's own time, and the fix is not what she handed over."""
    commits = COMMITS[:2] + [_pushed('fix', '2026-12-11T14:00:00Z', author=ANA)]
    assert review_facts.handed_over_commit(commits, '2026-12-11T14:00:00Z', AGENT,
                                           {'bbb'}) == 'bbb'


def test_handed_over_commit_is_hers_when_a_person_merged_master_in_before_reviewing():
    """A person updating the branch before they review did not change what was handed over."""
    commits = COMMITS[:2] + [_pushed('merge', '2026-12-11T14:00:00Z', author=ANA, parents=2)]
    assert review_facts.handed_over_commit(commits, '2026-12-11T15:00:00Z', AGENT,
                                           {'bbb'}) == 'bbb'


def test_handed_over_commit_is_a_person_s_merge_when_her_review_ran_on_it():
    """A merge of master a person made while her session still ran, and that her review then
    judged, is what she handed over."""
    commits = COMMITS[:2] + [_pushed('merge', '2026-12-11T14:00:00Z', author=ANA, parents=2)]
    assert review_facts.handed_over_commit(commits, '2026-12-11T15:00:00Z', AGENT,
                                           {'bbb', 'merge'}) == 'merge'


def test_handed_over_facts_are_the_latest_stored_for_that_commit_in_time():
    """Only answers stored for the handed-over commit by then count, the latest when the review
    ran twice, and the count says how often it ran; a later round's answers do not."""
    facts, stored = review_facts.handed_over_facts(RECORDS, 'bbb', '2026-12-11T15:00:00Z')
    assert (facts['answers'], stored) == (2, 2)


def test_handed_over_facts_are_none_for_a_commit_the_review_never_judged():
    """A commit pushed after the last review has no answers, whatever was stored before it."""
    assert review_facts.handed_over_facts(RECORDS, 'ccc', None) == (None, 0)


def _record(**overrides):
    return {'pr': 7, 'commit': 'a' * 40, 'recorded_at': '2026-12-11T10:00:00Z',
            'answers': _answers(), **overrides}


RECORD_PATH = f'pr-7/{"a" * 40}/review-facts-20261211T100000Z.json'


def test_is_record_accepts_what_the_store_step_writes():
    """A stored record under its own PR, commit and time counts."""
    assert review_facts.is_record(_record(), RECORD_PATH)


def test_is_record_keeps_a_record_written_under_other_questions():
    """A record from before a question existed, or holding one since removed, still counts: its
    missing answer reads unknown instead of the PR dropping out of the comparison."""
    answers = {**_answers(), 'a_retired_question': {'answer': 'x', 'reason': 'r'}}
    del answers['left_to_person']
    assert review_facts.is_record(_record(answers=answers), RECORD_PATH)


@pytest.mark.parametrize('stored', [
    [], 'text', {'commit': 'a' * 40},
    _record(answers=[]), _record(answers={'undo': 'revert_restores'}),
    _record(answers={'undo': {'answer': {'nested': 1}, 'reason': 'r'}}),
    # Stored under another PR's or commit's folder, or with a time its file name does not carry.
    _record(pr=8), _record(commit='b' * 40), _record(recorded_at='2026-12-01T00:00:00Z'),
    _record(recorded_at='2026'),
])
def test_is_record_refuses_what_the_store_step_could_not_have_written(stored):
    """A file on the evidence branch that is not a record for the PR, commit and time of its
    path is left out, since anyone who can push there can write one."""
    assert not review_facts.is_record(stored, RECORD_PATH)


def _review(user, state, body, when='2026-12-01T10:00:00Z'):
    return {'user': user, 'state': state, 'body': body, 'submitted_at': when}


def _comment(user, body, when='2026-12-01T09:00:00Z'):
    return {'user': user, 'body': body, 'created_at': when}


def _commit(author, when, parents=1):
    return {'author': author, 'parents': [{}] * parents,
            'commit': {'committer': {'date': when}}}


def _reaction(pull_request=None, reviews=(), review_comments=(), comments=(), commits=()):
    return review_facts.first_reaction(
        pull_request or MERGED,
        review_facts.first_person_event(reviews, review_comments, comments, commits, AGENT))


@pytest.mark.parametrize('reviews, comments, expected', [
    ([_review(ANA, 'APPROVED', '')], [], 'straight'),
    ([_review(ANA, 'APPROVED', 'LGTM!')], [], 'straight'),
    ([_review(ANA, 'APPROVED', 'LGTM, but rename the helper')], [], 'reacted'),
    ([_review(ANA, 'CHANGES_REQUESTED', '')], [], 'reacted'),
    ([_review(ANA, 'COMMENTED', '@alice-bot LGTM')], [], 'straight'),
    ([], [_comment(ANA, 'lgtm')], 'straight'),
    # A comment that only mentions her says nothing, so it is not an approval.
    ([], [_comment(ANA, '@alice-bot')], 'reacted'),
    # The question came before the approval, so the first look was not a plain LGTM.
    ([_review(ANA, 'APPROVED', 'LGTM')], [_comment(ANA, 'why not regenerate the tests?')],
     'reacted'),
    # A later comment does not undo a plain approval at the first look.
    ([_review(ANA, 'APPROVED', 'LGTM')],
     [_comment(ANA, 'one thing for later', when='2026-12-01T11:00:00Z')], 'straight'),
    # Bots and the agent herself are not the reviewer.
    ([_review(REVIEW_BOT, 'COMMENTED', 'Changes recommended'), _review(ANA, 'APPROVED', '')],
     [_comment(ALICE, 'Handing over')], 'straight'),
])
def test_first_reaction_reads_the_first_thing_a_person_did(reviews, comments, expected):
    """The first human event decides: a plain approval is `straight`, anything else `reacted`."""
    assert _reaction(reviews=reviews, comments=comments) == expected


def test_first_reaction_inline_comment_counts_once():
    """An inline comment is a reaction, and the empty review GitHub files with it adds nothing."""
    assert _reaction(
        reviews=[_review(ANA, 'COMMENTED', '', when='2026-12-01T08:00:00Z'),
                 _review(ANA, 'APPROVED', '', when='2026-12-01T12:00:00Z')],
        review_comments=[_comment(ANA, 'use the existing helper',
                                  when='2026-12-01T08:00:00Z')]) == 'reacted'


def test_first_reaction_own_commit_is_a_reaction_but_a_merge_of_master_is_not():
    """A reviewer finishing the work reacted; one who only merged master in before approving
    did not."""
    approval = [_review(ANA, 'APPROVED', 'LGTM')]
    assert _reaction(reviews=approval,
                     commits=[_commit(ANA, '2026-12-01T08:00:00Z')]) == 'reacted'
    assert _reaction(reviews=approval,
                     commits=[_commit(ANA, '2026-12-01T08:00:00Z', parents=2),
                              _commit(ALICE, '2026-11-30T08:00:00Z')]) == 'straight'


@pytest.mark.parametrize('pull_request, expected', [
    (MERGED, 'straight'), (ABANDONED, 'closed'), (OPEN, None),
])
def test_first_reaction_without_a_word(pull_request, expected):
    """With no event from a person, the PR's state says what happened: merged in silence, closed
    in silence, or still waiting."""
    assert _reaction(pull_request=pull_request) == expected


def test_first_person_event_gives_the_time_the_hand_over_ended():
    """The first event's time is what the stored answers are compared with."""
    event = review_facts.first_person_event(
        [_review(ANA, 'APPROVED', 'LGTM', when='2026-12-01T10:00:00Z')], [],
        [_comment(ANA, 'a question', when='2026-12-01T09:00:00Z')], [], AGENT)
    assert event == ('2026-12-01T09:00:00Z', False)


def test_first_person_event_ignores_what_people_wrote_after_the_pr_ended():
    """A comment on a PR already merged in silence does not turn its first reaction into a
    reaction."""
    late = [_comment(ANA, 'this broke the export', when='2026-12-05T09:00:00Z')]
    event = review_facts.first_person_event([], [], late, [], AGENT,
                                            ended_at='2026-12-02T10:00:00Z')
    assert event is None
    assert review_facts.first_reaction(MERGED, event) == 'straight'


def test_a_plain_approval_addressed_to_another_agent_is_read_for_that_agent():
    """The mention stripped is the agent's own, whoever the ledger runs for."""
    assert review_facts.is_plain_approval('@someone LGTM', 'someone')
    assert not review_facts.is_plain_approval('@someone LGTM', AGENT)


def test_first_person_event_a_comment_wins_over_an_approval_at_the_same_moment():
    """An approving review with an empty body files its inline comments at its own time; the
    comment is what the reviewer first said."""
    event = review_facts.first_person_event(
        [_review(ANA, 'APPROVED', '', when='2026-12-01T10:00:00Z')],
        [_comment(ANA, 'rename this', when='2026-12-01T10:00:00Z')], [], [], AGENT)
    assert event == ('2026-12-01T10:00:00Z', False)
