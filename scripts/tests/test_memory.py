"""Tests for Alice's memory: lines added and removed on the memory branch, sessions at once."""
import importlib.util
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "alice/memory.py"
SPEC = importlib.util.spec_from_file_location("memory", SCRIPT)
memory = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = memory
SPEC.loader.exec_module(memory)

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Alice", "GIT_AUTHOR_EMAIL": "alice@example.test",
    "GIT_COMMITTER_NAME": "Alice", "GIT_COMMITTER_EMAIL": "alice@example.test",
}
TODAY = date(2026, 10, 31)


def run_git(directory, *arguments):
    """Runs git in a test repository and returns its stripped stdout."""
    return subprocess.run(["git", "-C", str(directory), *arguments], check=True,
                          capture_output=True, text=True).stdout.strip()


def current_file():
    """The memory file's lines at the remote branch's tip."""
    return memory.read_file(memory.fetch_branch_tip("origin", memory.MEMORY_BRANCH))


def test_two_sessions_add_and_remove_lines_without_losing_each_others(tmp_path, monkeypatch):
    """Each change builds on the branch's latest tip, so every session's line lands, removing one
    leaves the others, and a line a person wrote stays as written."""
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--quiet", "--bare", str(remote))
    first, second = tmp_path / "first", tmp_path / "second"
    run_git(tmp_path, "clone", "--quiet", str(remote), str(first))
    run_git(tmp_path, "clone", "--quiet", str(remote), str(second))
    for name, value in GIT_IDENTITY.items():
        monkeypatch.setenv(name, value)

    def change(clone, apply):
        monkeypatch.chdir(clone)
        memory.change_memory(apply, "change")

    change(first, lambda lines: lines + ["- never run X on staging", ""])
    change(second, lambda lines: memory.added(lines, "the stack compiles slowly", "#1", TODAY))
    change(first, lambda lines: memory.added(lines, "pushes need the noreply address", "#2",
                                             TODAY))
    change(second, lambda lines: memory.removed(lines, "- the stack compiles slowly "
                                                       "(2026-10-31, #1)"))

    assert [line for line in current_file() if line.startswith("- ")] == [
        "- never run X on staging", "- pushes need the noreply address (2026-10-31, #2)"]
    assert run_git(remote, "rev-list", "--count", memory.MEMORY_BRANCH) == "4"


@pytest.mark.parametrize(("fact", "source", "message"), [
    ("two\nlines", "#1", "one line"),
    ("a fact\n", "#1", "one line"),
    ("a hidden\u200bfact", "#1", "invisible"),
    ("a fact", "4242", "the source is"),
])
def test_a_fact_that_is_not_one_visible_line_or_lacks_a_source_is_refused(fact, source, message):
    """A fact is one line a person reading the file sees whole, with the issue it came from."""
    with pytest.raises(ValueError, match=message):
        memory.added([], fact, source, TODAY)


def test_a_duplicate_is_refused_and_a_long_memory_still_takes_a_new_fact():
    """Facts never repeat, and a memory of any length takes a new fact, so a session never has to
    drop a lesson to add one."""
    with pytest.raises(ValueError, match="already remembered"):
        memory.added(["- a fact (2026-10-01, #1)"], "a fact", "#2", TODAY)
    long_memory = [f"- fact {number} (2026-10-01, #1)" for number in range(200)] + [""]
    assert memory.added(long_memory, "one more", "#2", TODAY)[-2:] == [
        "- one more (2026-10-31, #2)", ""]


def test_removing_a_fact_no_line_holds_is_refused():
    """A typo in a removal fails loudly instead of leaving the wrong line in place."""
    with pytest.raises(ValueError, match="no remembered line"):
        memory.removed(["- a fact (2026-10-01, #1)"], "a fcat")
    with pytest.raises(ValueError, match="name the fact"):
        memory.removed(["# Alice's memory", "", "- a fact (2026-10-01, #1)", ""], "")


def test_any_line_can_be_removed_and_the_rest_stays_byte_for_byte(tmp_path, monkeypatch):
    """A line a person wrote in another form is removable too, and a removal keeps every other
    line and the final newline as written."""
    remote = tmp_path / "remote.git"
    clone = tmp_path / "clone"
    run_git(tmp_path, "init", "--quiet", "--bare", str(remote))
    run_git(tmp_path, "clone", "--quiet", str(remote), str(clone))
    for name, value in GIT_IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(clone)
    written = ["# Alice's memory", "", "* never run X", "- a fact (2026-10-01, #1)", ""]
    memory.change_memory(lambda lines: written, "by hand")

    memory.change_memory(lambda lines: memory.removed(lines, "* never run X"), "remove")

    tip = memory.fetch_branch_tip("origin", memory.MEMORY_BRANCH)
    assert run_git(clone, "show", f"{tip}:{memory.MEMORY_FILE}") + "\n" == (
        "# Alice's memory\n\n- a fact (2026-10-01, #1)\n")
    assert memory.read_file(tip)[-1] == ""


@pytest.mark.parametrize("named", [
    "Drop this one.",
    "Drop this one. (2026-11-02, #2)",
    "- Drop this one. (2026-11-02, #2)",
])
def test_a_line_is_removed_by_the_text_show_prints_with_or_without_its_ending(named):
    """Sessions copy a line from `show` whole, without its dash, or as the bare fact; each
    removes that line only."""
    lines = ["# Alice", "- Keep this one. (2026-11-01, #1)",
             "- Drop this one. (2026-11-02, #2)", ""]
    assert memory.removed(lines, named) == [lines[0], lines[1], ""]


def test_a_name_removes_only_a_remembered_line_and_never_two():
    """A name two lines hold is refused rather than applied to both, a whole pasted line removes
    that line alone, and a dash-led name never strips its way to a heading."""
    with pytest.raises(ValueError, match="no remembered line"):
        memory.removed(["# Alice", "- a fact (2026-10-01, #1)", ""], "- # Alice")
    with pytest.raises(ValueError, match="2 lines hold"):
        memory.removed(["- a fact (2026-10-01, #1)", "- a fact", ""], "a fact")
    assert memory.removed(["- a fact (2026-10-01, #1)", "- a fact", ""], "- a fact") == [
        "- a fact (2026-10-01, #1)", ""]


def test_a_lesson_lands_after_other_sessions_win_five_pushes_in_a_row(tmp_path, monkeypatch):
    """A session that five other pushes beat in a row reapplies its change to each newer tip, waits
    a random time up to the attempt number before each retry, and lands its lesson without dropping
    theirs."""
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--quiet", "--bare", str(remote))
    session, rival = tmp_path / "session", tmp_path / "rival"
    run_git(tmp_path, "clone", "--quiet", str(remote), str(session))
    run_git(tmp_path, "clone", "--quiet", str(remote), str(rival))
    for name, value in GIT_IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(session)
    # The namespace of the evidence module memory.py pushes through, whichever copy is loaded.
    evidence_globals = memory.push_onto_branch.__globals__
    ranges, waits = [], []
    monkeypatch.setitem(evidence_globals, "random", SimpleNamespace(
        uniform=lambda low, high: ranges.append((low, high)) or high))
    monkeypatch.setitem(evidence_globals, "time", SimpleNamespace(sleep=waits.append))
    calls = []

    def apply(lines):
        calls.append(lines)
        if len(calls) <= 5:
            # Another session pushes after this one fetched its tip, so this push is refused.
            rival_add = subprocess.run(
                [sys.executable, str(SCRIPT), "add", "--source", f"#{len(calls) + 1}"],
                cwd=rival, input=f"rival lesson {len(calls)}\n", text=True, capture_output=True,
                timeout=60, check=False)
            assert rival_add.returncode == 0, rival_add.stderr
        return memory.added(lines, "my lesson", "#1", TODAY)

    memory.change_memory(apply, "add")

    assert [sum(line.startswith("- ") for line in lines) for lines in calls] == [0, 1, 2, 3, 4, 5]
    assert ranges == [(0, attempt) for attempt in range(1, 6)] and waits == [1, 2, 3, 4, 5]
    assert sorted(memory.line_fact(line) for line in current_file() if line.startswith("- ")) == [
        "my lesson"] + [f"rival lesson {number}" for number in range(1, 6)]


def test_history_lists_every_stay_of_a_line_with_its_days(tmp_path, monkeypatch):
    """A line a merge or a drop took out of the file still shows in the history with the day it
    left, and one written again after its removal shows once per stay."""
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--quiet", "--bare", str(remote))
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "--quiet", str(remote), str(clone))
    monkeypatch.chdir(clone)
    days = iter(["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-09"])

    def change(apply):
        day = next(days)
        for name, value in GIT_IDENTITY.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("GIT_AUTHOR_DATE", f"{day}T12:00:00+00:00")
        memory.change_memory(apply, "change")

    change(lambda lines: memory.added(lines, "the stack keeps its database", "#1", TODAY))
    change(lambda lines: memory.added(lines, "previews time out", "#2", TODAY))
    change(lambda lines: memory.removed(lines, "the stack keeps its database"))
    change(lambda lines: memory.added(lines, "the stack keeps its database", "#1", TODAY))

    tip = memory.fetch_branch_tip("origin", memory.MEMORY_BRANCH)
    assert memory.history(tip) == [
        ("2026-11-01", "2026-11-03", "- the stack keeps its database (2026-10-31, #1)"),
        ("2026-11-02", None, "- previews time out (2026-10-31, #2)"),
        ("2026-11-09", None, "- the stack keeps its database (2026-10-31, #1)"),
    ]
    assert memory.history(None) == []


def test_history_keeps_one_stay_for_a_line_a_commit_only_moved(tmp_path, monkeypatch):
    """A hand edit that reorders the file shows the moved line as removed and added in one commit:
    its stay goes on, so its later removal still closes it."""
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--quiet", "--bare", str(remote))
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "--quiet", str(remote), str(clone))
    monkeypatch.chdir(clone)
    for name, value in GIT_IDENTITY.items():
        monkeypatch.setenv(name, value)

    def change(day, apply):
        monkeypatch.setenv("GIT_AUTHOR_DATE", f"{day}T12:00:00+00:00")
        memory.change_memory(apply, "change")

    change("2026-11-01", lambda lines: lines + ["- alpha", "- beta", "- gamma", ""])
    change("2026-11-02", lambda lines: [*lines[:-4], "- gamma", "- alpha", "- beta", ""])
    change("2026-11-03", lambda lines: memory.removed(lines, "gamma"))

    tip = memory.fetch_branch_tip("origin", memory.MEMORY_BRANCH)
    assert memory.history(tip) == [
        ("2026-11-01", None, "- alpha"), ("2026-11-01", None, "- beta"),
        ("2026-11-01", "2026-11-03", "- gamma"),
    ]


def test_history_reads_every_commit_from_a_shallow_clone_and_from_a_subdirectory(
        tmp_path, monkeypatch):
    """A cloud session's clone is shallow and a command may run below the repository's root: the
    history still shows a line removed before the cut and each line's own day, and the clone's
    other branches stay cut."""
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(remote))
    writer = tmp_path / "writer"
    run_git(tmp_path, "clone", "--quiet", str(remote), str(writer))
    monkeypatch.chdir(writer)
    for name, value in GIT_IDENTITY.items():
        monkeypatch.setenv(name, value)
    for number in range(3):
        run_git(writer, "commit", "--quiet", "--allow-empty", "-m", f"work {number}")
    run_git(writer, "push", "--quiet", "origin", "HEAD:main")
    for day, apply in [
            ("2026-11-01", lambda lines: lines + ["- alpha", "- beta", ""]),
            ("2026-11-02", lambda lines: memory.removed(lines, "alpha")),
            ("2026-11-03", lambda lines: lines[:-1] + ["- gamma", ""])]:
        monkeypatch.setenv("GIT_AUTHOR_DATE", f"{day}T12:00:00+00:00")
        memory.change_memory(apply, "change")
    shallow = tmp_path / "shallow"
    run_git(tmp_path, "clone", "--quiet", "--depth=1", "--no-single-branch",
            f"file://{remote}", str(shallow))
    (shallow / "below").mkdir()
    monkeypatch.chdir(shallow / "below")

    assert memory.history(memory.fetch_whole_branch()) == [
        ("2026-11-01", "2026-11-02", "- alpha"), ("2026-11-01", None, "- beta"),
        ("2026-11-03", None, "- gamma"),
    ]
    assert run_git(shallow, "rev-list", "--count", "origin/main") == "1"
