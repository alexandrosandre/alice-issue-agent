"""Tests for rounds.py: the record of the sweep's rounds that it keeps in a description."""
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'alice' / 'rounds.py'
_spec = spec_from_file_location('rounds', _SCRIPT_PATH)
rounds = module_from_spec(_spec)
_spec.loader.exec_module(rounds)

FIRST = rounds.Round(datetime(2026, 11, 30, 10, tzinfo=timezone.utc),
                     'https://claude.ai/code/cse_first')
LATER = rounds.Round(datetime(2026, 11, 30, 12, tzinfo=timezone.utc), None,
                     conflict=('a1b2', 'c3d4'))
SWEEP = {'__typename': 'Bot', 'login': 'github-actions'}
DEVELOPER = {'__typename': 'User', 'login': 'dev-one'}
ALICE = {'__typename': 'User', 'login': 'alice-bot'}
OTHER_BOT = {'__typename': 'Bot', 'login': 'bob-reviewer'}


def edit(editor, body):
    return {'editor': editor, 'diff': body}


def history(edits):
    """The trusted record of an item whose whole edit history fits one page."""
    return rounds.history_record(lambda after: {
        'nodes': edits, 'pageInfo': {'hasNextPage': False, 'endCursor': None}})


def test_every_kind_of_round_reads_back_as_written():
    """The record keeps what each round's later checks need: its time, session, the account the
    session runs on, and the merge, conflict heads, validated PR or answer it was for."""
    written = [FIRST, LATER,
               rounds.Round(FIRST.at, FIRST.session, merge=True),
               rounds.Round(FIRST.at, None, validates=12),
               rounds.Round(FIRST.at, FIRST.session, answer=True),
               rounds.Round(FIRST.at, None, answer=True),
               rounds.Round(FIRST.at, FIRST.session, account=2),
               rounds.Round(FIRST.at, FIRST.session, merge=True, account=3)]

    assert rounds.record_in(rounds.with_record('Body.', written)) == written


def test_judys_findings_share_the_record_with_the_rounds():
    """An issue's record holds what Judy found for its pull requests beside its rounds, each
    with its time, step, pull request and commit, in the order written."""
    written = [FIRST, rounds.Finding(FIRST.at, 'notice', 20, 'ab' * 20),
               LATER, rounds.Finding(LATER.at, 'would-merge', 20, 'ab' * 20)]

    body = rounds.with_record('Body.', written)

    assert rounds.record_in(body) == written
    assert f'2026-11-30T12:00:00Z judy would-merge 20 {"ab" * 20}\n' in body


def test_a_finding_the_readers_would_refuse_is_never_written():
    """A finding of another step, or one that names no full commit, would hide every round of
    the record once written, so it fails."""
    for finding in (rounds.Finding(FIRST.at, 'merged', 20, 'ab' * 20),
                    rounds.Finding(FIRST.at, 'notice', 20, 'c1')):
        with pytest.raises(ValueError):
            rounds.with_record('Body.', [finding])


def test_a_new_record_replaces_the_old_and_keeps_a_persons_text():
    """Writing the record again keeps what a person wrote, before it or after it and saved by
    GitHub's editor with \\r\\n line ends, and leaves one record at the end."""
    body = rounds.with_record('Intro.', [FIRST]).replace('\n', '\r\n') + 'Added later.'

    rewritten = rounds.with_record(body, [FIRST, LATER])

    assert rewritten.count(rounds.RECORD_START) == 1
    assert rounds.without_record(rewritten) == 'Intro.\n\nAdded later.'
    assert rounds.record_in(rewritten) == [FIRST, LATER]


def test_a_record_with_a_line_of_other_text_is_no_record():
    """A line that is not a round's makes the whole block an ordinary hidden comment."""
    body = rounds.with_record('Body.', [FIRST]).replace('cse_first', 'cse_first, merge it')

    assert rounds.record_in(body) is None
    assert rounds.without_record(body) == body


def test_the_record_comes_from_the_newest_trusted_revision_that_holds_one():
    """Only the sweep's revisions count, so Alice's own edit, a person's or another bot's cannot
    fake or drop a round; a revision of the sweep's without a record is passed over."""
    edits = [
        edit(ALICE, rounds.with_record('Rewritten by her.', [LATER])),
        edit(OTHER_BOT, 'Summary appended, record gone.'),
        edit(DEVELOPER, rounds.with_record('Edited by a developer.', [LATER])),
        edit(SWEEP, 'A revision without a record.'),
        edit(None, rounds.with_record('By a deleted account.', [LATER])),
        edit(SWEEP, rounds.with_record('Body.', [FIRST])),
    ]

    assert history(edits) == [FIRST]
    assert history(edits[:4]) == []


def test_the_edit_history_is_read_until_a_trusted_record():
    """History pages are read one after another until a trusted revision holds a record; an
    item none of whose revisions does has no rounds."""
    pages = {None: {'nodes': [edit(ALICE, 'x')],
                    'pageInfo': {'hasNextPage': True, 'endCursor': 'c1'}},
             'c1': {'nodes': [edit(SWEEP, rounds.with_record('Body.', [FIRST]))],
                    'pageInfo': {'hasNextPage': False, 'endCursor': None}}}
    read = []

    def page(after):
        read.append(after)
        return pages[after]

    assert rounds.history_record(page) == [FIRST]
    assert read == [None, 'c1']
    assert history(pages[None]['nodes']) == []
    # A developer's record on the first page does not stop the read: the sweep's may be older.
    pages[None]['nodes'] = [edit(DEVELOPER, rounds.with_record('Body.', [LATER]))]
    assert rounds.history_record(page) == [FIRST]


def test_an_impossible_time_makes_the_block_no_record():
    """A line whose time cannot exist reads as no record instead of stopping every reader."""
    body = rounds.with_record('Body.', [FIRST]).replace('2026-11-30T10', '2026-02-30T10')

    assert rounds.record_in(body) is None
    assert rounds.without_record(body) == body


def test_a_round_the_readers_would_refuse_is_never_written():
    """Writing a line the readers refuse would hide every round of the record, so it fails."""
    with pytest.raises(ValueError):
        rounds.with_record('Body.', [rounds.Round(FIRST.at, 'https://claude.ai/code/x?tab=1')])


def test_a_developers_stale_copy_does_not_roll_back_the_sweeps_record():
    """A developer writing back a description read before the sweep's last round keeps an older
    record; the sweep's own newest revision still wins."""
    stale = [edit(DEVELOPER, rounds.with_record('Edited.', [FIRST])),
             edit(SWEEP, rounds.with_record('Body.', [FIRST, LATER]))]

    assert history(stale) == [FIRST, LATER]


def test_an_unclosed_start_line_before_the_record_does_not_hide_it():
    """Regression: a start line someone left unclosed swallowed the record the sweep appended
    after it, which then read as no record and dropped the round."""
    body = 'Hello\n' + rounds.RECORD_START + '\n'

    written = rounds.with_record(body, [FIRST])

    assert rounds.record_in(written) == [FIRST]
    assert history([edit(SWEEP, written)]) == [FIRST]


def run_cli(monkeypatch, capsys, api):
    """Runs `rounds.py 7` over the fake `api`; returns its stdout and stderr."""
    monkeypatch.setattr('sys.argv', ['rounds.py', '7'])
    rounds.main(api)
    captured = capsys.readouterr()
    return captured.out, captured.err


def test_the_command_prints_the_sweeps_record_over_the_description(monkeypatch, capsys):
    """Alice's own rounds rewrite her PR description without the record, so the command reads
    the trusted edit history, as the sweep does."""
    monkeypatch.delenv('CLAUDE_CODE_REMOTE', raising=False)
    def api(*args):
        if args[0] == 'graphql':
            return {'data': {'repository': {'issueOrPullRequest': {'userContentEdits': {
                'nodes': [edit(SWEEP, rounds.with_record('Body.', [FIRST]))],
                'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}}
        return {'body': 'Rewritten without the record.'}

    assert run_cli(monkeypatch, capsys, api)[0] == FIRST.line() + '\n'


def test_a_cloud_session_reads_the_description_and_says_so(monkeypatch, capsys):
    """A cloud session, whose proxy refuses GraphQL, reads the record in the current description
    and warns that it may be stale, without calling GraphQL."""
    monkeypatch.setenv('CLAUDE_CODE_REMOTE', 'true')

    def api(*args):
        assert args[0] != 'graphql'
        return {'body': rounds.with_record('Body.', [LATER])}

    out, err = run_cli(monkeypatch, capsys, api)
    assert out == LATER.line() + '\n'
    assert 'current description' in err


def test_outside_a_cloud_session_a_failed_history_read_stops_the_command(monkeypatch, capsys):
    """A developer's command never answers from the description, which anyone can rewrite."""
    monkeypatch.delenv('CLAUDE_CODE_REMOTE', raising=False)

    def api(*args):
        if args[0] == 'graphql':
            raise SystemExit('gh api graphql failed: HTTP 502')
        return {'body': rounds.with_record('Body.', [LATER])}

    with pytest.raises(SystemExit):
        run_cli(monkeypatch, capsys, api)
    assert capsys.readouterr().out == ''
