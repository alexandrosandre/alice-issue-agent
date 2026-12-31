"""Tests for wait_preview.py: when the wait for a PR's preview ends, and what it reports."""
import subprocess
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import mock

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'alice' / 'wait_preview.py'
_spec = spec_from_file_location('wait_preview', _SCRIPT_PATH)
wait_preview = module_from_spec(_spec)
_spec.loader.exec_module(wait_preview)

HEAD = 'ab12cd3' + '0' * 33
EARLIER = 'ef45ab6'
URL = 'https://alice-12-filter-orders.preview.example.com'


def comment(title, commit, detail=f'- Preview: {URL}', author='github-actions[bot]'):
    """A preview comment as preview-publish.yml writes it."""
    body = '\n'.join([wait_preview.MARKER, title, '', '- Branch: `alice-12-filter-orders`',
                      f'- Commit: `{commit}`', detail, '- Workflow: [Run #1](x)'])
    return {'user': {'login': author}, 'body': body}


def run(readings, deploys_nothing=False):
    """Runs main on PR 20 and HEAD, each poll reading the next list of comments (or raising
    it, when it is an exception); returns the exit code."""
    with mock.patch.object(wait_preview, 'read_comments', side_effect=readings), \
            mock.patch.object(wait_preview, 'same_code', return_value=deploys_nothing), \
            mock.patch.object(wait_preview.time, 'sleep'), \
            mock.patch.object(wait_preview.sys, 'argv', ['wait_preview.py', '20', HEAD]):
        return wait_preview.main()


def test_waits_through_the_deployment_of_the_head_and_returns_the_url(capsys):
    """An in-progress comment for the head is waited out; the deployed one ends the wait."""
    code = run([[comment('Preview deployment in progress', HEAD[:7])],
                [comment('Preview deployed', HEAD[:7])]])
    assert code == 0
    assert capsys.readouterr().out.strip().endswith(URL)


def test_a_failed_deployment_of_the_head_ends_the_wait_as_failed():
    """A failure is final: waiting longer would not deploy anything."""
    code = run([[comment('Preview deployment failed', HEAD[:7],
                         '- Status: failed before a preview URL was available.')]])
    assert code == 1


def test_an_earlier_deployment_serves_when_the_push_changed_nothing_the_workflow_watches():
    """A push outside the workflow's paths deploys nothing, so the earlier deployment stands."""
    assert run([[comment('Preview deployed', EARLIER)]], deploys_nothing=True) == 2


def test_an_earlier_deployment_is_waited_past_when_the_push_changed_watched_files():
    """Right after a push the comment shows the previous deployment until the new run starts."""
    code = run([[comment('Preview deployed', EARLIER)], [comment('Preview deployed', HEAD[:7])]])
    assert code == 0


def test_a_canceled_earlier_deployment_is_never_taken_as_serving():
    """A superseded run writes 'canceled' for its commit over the new run's comment: the head
    changed watched files, so its own deployment is the answer."""
    code = run([[comment('Preview deployment canceled', EARLIER, '- Status: canceled')],
                [comment('Preview deployed', HEAD[:7])]])
    assert code == 0


def test_a_comment_quoting_the_marker_from_anyone_else_is_ignored(capsys):
    """Anyone can post the marker with another URL; only the workflow's own comment counts."""
    impostor = comment('Preview deployed', HEAD[:7], '- Preview: https://attacker.example',
                       author='someone')
    code = run([[impostor, comment('Preview deployed', HEAD[:7])]])
    assert code == 0
    assert 'attacker' not in capsys.readouterr().out


def test_a_failed_read_of_the_comments_is_retried():
    """One proxy error is not the deployment's answer."""
    error = subprocess.CalledProcessError(1, 'rest.py', stderr='502')
    assert run([error, [comment('Preview deployed', HEAD[:7])]]) == 0


def test_comments_and_blank_lines_inside_the_push_paths_do_not_end_the_list(tmp_path):
    """A comment explaining one pattern must not hide the patterns listed after it."""
    workflow = tmp_path / 'preview-publish.yml'
    workflow.write_text('\n'.join([
        'on:',
        '  push:',
        '    paths:',
        "      - 'frontend/**'",
        '      # The web app inlines the client library.',
        "      - 'clients/js/dist/client.min.js'",
        '',
        "      - 'backend/**'",
        '  pull_request:',
        '    paths:',
        "      - 'docs/**'",
    ]))
    with mock.patch.object(wait_preview, 'WORKFLOW', workflow):
        assert wait_preview.watched_paths() == ['frontend/**',
                                                'clients/js/dist/client.min.js',
                                                'backend/**']


def test_a_diff_touching_a_watched_path_deploys(monkeypatch):
    """A change under backend/ rebuilds the preview; one in a design doc does not."""
    def diff(names):
        return mock.Mock(stdout='\n'.join(names))
    monkeypatch.setattr(wait_preview, 'watched_paths', lambda: ['frontend/**', 'backend/**'])
    with mock.patch.object(wait_preview.subprocess, 'run', return_value=diff(['backend/a.ts'])):
        assert not wait_preview.deploys_nothing(EARLIER, HEAD)
    with mock.patch.object(wait_preview.subprocess, 'run', return_value=diff(['docs/a.md'])):
        assert wait_preview.deploys_nothing(EARLIER, HEAD)


def test_a_failed_earlier_deployment_with_the_same_code_ends_the_wait_as_failed():
    """No run will deploy a docs-only head, so the earlier failure is the answer."""
    code = run([[comment('Preview deployment failed', EARLIER, '- Status: failed')]],
               deploys_nothing=True)
    assert code == 1


def test_a_commit_git_cannot_compare_is_waited_past():
    """A shown commit missing from the clone is no answer; the head's own deployment is."""
    error = subprocess.CalledProcessError(128, 'git', stderr='bad object')
    with mock.patch.object(wait_preview, 'deploys_nothing', side_effect=error):
        assert not wait_preview.same_code(EARLIER, HEAD)
