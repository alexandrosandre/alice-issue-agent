"""Tests for the commit-msg hook that refuses a hard-wrapped commit body in Alice's sessions."""
import os
import subprocess
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / 'alice' / 'commit-msg'
_spec = spec_from_loader('commit_msg', SourceFileLoader('commit_msg', str(HOOK)))
commit_msg = module_from_spec(_spec)
_spec.loader.exec_module(commit_msg)

TITLE = '[tools] The exporter warns when it cannot lay out a report\n\n'
WRAPPED = TITLE + """When the report exporter cannot find where to place the header or the closing
summary, it now warns at build time instead of skipping in silence.

Fixes #12
"""

# The fixture keeps each paragraph and list item on one line, as the hook asks.
# pylint: disable=line-too-long
ONE_LINE_PARAGRAPHS = TITLE + """When the report exporter cannot find where to place the header or the closing summary, it now warns at build time instead of skipping in silence.

Checked:
- build on versions 5 and 6, master against the branch, with the issue's file shapes and the template's own files
  - a nested item under it
- run the build of each template on its own:
    npx exporter build --format csv --no-header --no-cache
1. the red run fails on the assertion

Checked against the issue's examples, each one as its reporter sent it:
curl -s https://example.com/x

```
npx exporter build --format csv --no-header --no-cache
npx exporter build --format pdf --no-header --no-cache
```

~~~
the same command as a long line inside a tilde fence goes on and on and
on and on
~~~

Part of #12
Resolves #13
Claude-Session: https://claude.ai/code/session_0123456789
Co-Authored-By: Someone <someone@example.com>
"""
# pylint: enable=line-too-long


def test_wrapped_paragraph_is_found():
    """A paragraph broken at about 75 characters is reported."""
    assert commit_msg.wrapped_lines(WRAPPED) == [(
        'When the report exporter cannot find where to place the header or the closing',
        'summary, it now warns at build time instead of skipping in silence.')]


def test_unwrapped_body_with_lists_code_and_trailers_passes():
    """One-line paragraphs and list items, nested items, code under a list item or after a colon,
    fenced code of either kind, and trailer lines are not wrapped prose."""
    assert commit_msg.wrapped_lines(ONE_LINE_PARAGRAPHS) == []


@pytest.mark.parametrize('body', [
    'Reproduce it with these two commands on the branch, from the package root\n'
    '  npx exporter build --format csv --no-header --no-cache\n'
    '  npx exporter build --format pdf --no-header --no-cache\n',
    '- run the build of each template on its own, then compare the two folders\n'
    '  npx exporter build --format csv --no-header --no-cache\n'
    '  npx exporter build --format pdf --no-header --no-cache\n',
    '- Results of the replay on the two templates and on master and the branch\n'
    '  | a | b |\n',
    '> The reviewer asked for the exporter to rewrite only the line it writes\n'
    '> > a nested reply quoting the reviewer once more, at a deeper level\n',
    '> - Verified the CSV export against both supported report templates\n'
    '> - Verified the PDF export against both supported report templates\n',
    '- build on versions 5 and 6, master against the branch, with the issue\'s file shapes\n'
    '  and the template\'s own files\n',
    '- Checked the build of each template with these two commands, one per format\n'
    '    npx exporter build --format csv --no-header --no-cache\n'
    '    npx exporter build --format pdf --no-header --no-cache\n',
    'Checked the build of each template on both formats, against master.\n'
    'npx exporter build --format csv --no-header --no-cache\n',
    '> ```\n'
    '> npx exporter build --format csv --no-header --no-cache --template bare\n'
    '> npx exporter build --format pdf --no-header --no-cache --template bare\n'
    '> ```\n',
    '````\n```\n'
    'the text of a fenced example inside a longer fence goes on past its line and\n'
    'on and on\n```\n````\n',
    '\t```\nnpx exporter build --format csv --no-header --no-cache\n'
    'npx exporter build --format pdf --no-header --no-cache\n\t```\n',
    '```--no-cache``` is the flag the build takes now, as the README says.\n\n'
    '```\nnpx exporter build --format csv --no-header --no-cache\n'
    'npx exporter build --format pdf --no-header --no-cache\n```\n',
    '- ```sh\n  npx exporter build --format csv\n  ```\n\n'
    'The exporter now warns on both templates.\n\n'
    '```\nnpx exporter build --format csv --no-header --no-cache\n'
    'npx exporter build --format pdf --no-header --no-cache\n```\n',
    '```markdown\nSteps:\n- ```\n'
    'The wrapped prose inside the example fence goes on past the line and\n'
    'on and on.\n```\n',
    '- ```sh\n  npx exporter build\n- second item\n\nParagraph.\n\n'
    '```\nnpx exporter build --format csv --no-header --no-cache\n'
    'npx exporter build --format pdf --no-header --no-cache\n```\n',
    '- 1. ```sh\n     npx\n     ```\n\nParagraph.\n\n'
    '```\nnpx exporter build --format csv --no-header --no-cache\n'
    'npx exporter build --format pdf --no-header --no-cache\n```\n',
    '-\tVerified the CSV export against both supported report templates and\n'
    'more text here.\n',
    'Operating system | Export verification | Runtime smoke check\n'
    '--- | --- | ---\n',
    'https://github.com/example-org/monorepo/actions/runs/1234567890/job/2345678901\n'
    'https://github.com/example-org/monorepo/actions/runs/1234567891/job/2345678902\n',
])
def test_lists_quotes_and_indented_lines_are_never_refused(body):
    """Only plain paragraphs before any fence are checked, so commands, tables, nested quotes,
    list items (a wrapped one included), fenced examples however nested, and lines of one token
    never get a valid message refused: a missed wrap costs nothing."""
    assert commit_msg.wrapped_lines(TITLE + body) == []


@pytest.mark.parametrize('line', [
    'The customer wrote \u201cthe page shows no orders since Monday morning.\u201d',
    'The page shows no orders for this account since Monday morning, **every day.**',
    'The page showed orders for this account on Monday, then nothing at all\u2026',
])
def test_sentence_closed_inside_quotes_or_emphasis_ends(line):
    """A sentence that closes inside curly quotes or emphasis, or on an ellipsis, ends the line."""
    assert commit_msg.wrapped_lines(TITLE + line + '\nwe checked it.\n') == []


def test_wrap_before_a_fence_is_found():
    """A wrapped paragraph before the body's first fence is reported."""
    message = (TITLE + 'When the report exporter cannot find where to place the header or the '
               'closing\n'
               'summary, it now warns at build time.\n\n```\nnpx exporter build\n```\n')
    assert commit_msg.wrapped_lines(message) == [(
        'When the report exporter cannot find where to place the header or the closing',
        'summary, it now warns at build time.')]


@pytest.mark.parametrize('reference', ['Fixes', 'Part of', 'Closes', 'Resolves', 'Refs'])
def test_issue_reference_right_after_a_line_passes(reference):
    """An issue reference is no prose, even right after a long line that leaves its sentence
    open."""
    message = (TITLE + 'The exporter now warns when it cannot find where to place the header\n'
               f'{reference} #12\n')
    assert commit_msg.wrapped_lines(message) == []


@pytest.mark.parametrize('line', [
    'The build now keeps the adapter version the package ships (see #13)',
    'The page shows the integration under the name the customer gave it, "Ads"',
    'The run that showed it is https://github.com/example-org/monorepo/actions/runs/1234567890',
])
def test_complete_line_without_a_full_stop_ends(line):
    """A line that ends on a closing bracket or quote, or on a URL, is complete, so the next
    line is no continuation of it."""
    assert commit_msg.wrapped_lines(TITLE + line + '\nthen the next line goes on.\n') == []


@pytest.mark.parametrize('line', [
    'The fix is **not** in this PR; the exporter warns on _both templates_',
    'The build now keeps the adapter version the package ships, see #13',
    'The build now keeps the adapter version the package ships, 2.3.1',
    'The build now writes the adapter line into config/exports.yaml',
])
def test_complete_line_before_a_capital_passes(line):
    """A long line followed by one that starts with a capital is read as two, however it ends."""
    assert commit_msg.wrapped_lines(TITLE + line + '\nThe next line starts a new one.\n') == []


@pytest.mark.parametrize('trailer', [
    'Claude-Session: https://claude.ai/code/session_0123456789',
    'Co-Authored-By: Someone <someone@example.com>',
])
def test_trailer_right_after_a_line_passes(trailer):
    """A `Key: value` trailer is no prose, even right after a long line that leaves its sentence
    open."""
    message = (TITLE + 'The exporter now warns when it cannot find where to place the header\n'
               + trailer + '\n')
    assert commit_msg.wrapped_lines(message) == []


def test_text_below_the_verbose_cut_line_is_ignored():
    """What `git commit -v` adds below its cut line is the diff, which git strips."""
    message = (TITLE + 'One paragraph on one line.\n'
               '# ------------------------ >8 ------------------------\n'
               'a long line of the diff that git shows below the cut line and strips\n'
               'the next line of that diff\n')
    assert commit_msg.wrapped_lines(message) == []


def test_only_long_lines_count_as_wrapped():
    """A line under 50 characters that leaves its sentence open, or a long one that ends it, is
    no broken paragraph; at 50 characters an open sentence is."""
    short = 'x' * 47 + ' a'
    assert commit_msg.wrapped_lines(TITLE + short + '\nnext line\n') == []
    assert len(commit_msg.wrapped_lines(TITLE + short + 'b\nnext line\n')) == 1
    ended = 'The first run stored every order of the batch under one customer (#14).'
    assert commit_msg.wrapped_lines(TITLE + ended + '\nThe second run is right.\n') == []


def test_git_refuses_a_wrapped_commit(tmp_path):
    """Installed as the clone's commit-msg hook, it stops `git commit` with the fix named, and a
    message with one-line paragraphs commits."""
    # A caller's GIT_* variables (a git hook exports GIT_DIR) would point git at its repository.
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    git = ['git', '-C', str(tmp_path), '-c', 'user.name=Alice', '-c', 'user.email=a@example.com']
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True, env=environment)
    hooks = tmp_path / '.git' / 'hooks'
    hooks.mkdir(exist_ok=True)
    (hooks / 'commit-msg').write_bytes(HOOK.read_bytes())
    (hooks / 'commit-msg').chmod(0o755)
    refused = subprocess.run(git + ['commit', '-q', '--allow-empty', '-m', WRAPPED],
                             capture_output=True, text=True, check=False, env=environment)
    assert refused.returncode != 0
    assert 'each paragraph of the body on a single line' in refused.stderr
    accepted = subprocess.run(git + ['commit', '-q', '--allow-empty', '-m', ONE_LINE_PARAGRAPHS],
                              capture_output=True, text=True, check=False, env=environment)
    assert accepted.returncode == 0, accepted.stderr
