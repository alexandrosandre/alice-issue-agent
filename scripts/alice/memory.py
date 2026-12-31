#!/usr/bin/env python3
"""Alice's memory: one-line facts she learned on earlier issues, kept as MEMORY.md on the
`alice-memory` branch (design D41, `docs/design.md`).

  memory.py show                    print the memory file as it is
  memory.py add --source "#N"       remember the fact on stdin as "- FACT (YYYY-MM-DD, #N)",
                                    from issue or PR N
  memory.py remove                  forget the line holding the fact on stdin, given bare or as
                                    `show` prints the line
  memory.py history                 print every line the file ever held, oldest first, as
                                    "WRITTEN | REMOVED or in memory | LINE", for the weekly
                                    learning pass: a line it shows as removed may have been false

The fact comes on stdin, from a quoted heredoc (<<'EOF'), so no shell ever expands text that
came from an earlier session. Quote the source: an unquoted #N starts a shell comment.

Each change is one commit built on the branch's latest tip with git plumbing, so sessions running
at once never overwrite each other's lines and the checkout is never touched.
"""
import argparse
import re
import subprocess
import sys
import tempfile
import unicodedata
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from evidence import commit_on_tip, fetch_branch_tip, git, push_onto_branch

MEMORY_BRANCH = "alice-memory"
MEMORY_FILE = "MEMORY.md"
MAX_FACT_LENGTH = 300
HEADER = ("# Alice's memory\n\nFacts Alice learned on earlier issues, each a claim to check before "
          "relying on it (`alice` skill, Memory).\n")
SOURCE = re.compile(r"#\d+")
# Alice's lines end in their date and source; a line a person wrote by hand may not.
DATED_LINE = re.compile(r"- (?P<fact>.+) \(\d{4}-\d{2}-\d{2}, #\d+\)")


def read_file(tip):
    """Returns the memory file's lines at a branch tip exactly as written, or the header's while
    the branch or its file does not exist."""
    if tip is None:
        return HEADER.split("\n")
    path = f"{tip}:{MEMORY_FILE}"
    if subprocess.run(["git", "cat-file", "-e", path], capture_output=True, check=False).returncode:
        return HEADER.split("\n")
    # Not evidence.git(), which strips the output and would drop the file's final newline.
    return subprocess.run(["git", "show", path], check=True, capture_output=True,
                          text=True).stdout.split("\n")


def line_fact(line):
    """Returns the fact a remembered line holds, without its date and source."""
    dated = DATED_LINE.fullmatch(line)
    return dated.group("fact") if dated else line[2:]


def added(file_lines, fact, source, today):
    """Returns the file's lines with the fact appended, refusing a duplicate or a fact that is not
    one visible line. No session drops a line to make room: the weekly learning pass keeps the file
    within the size every session reads whole (design D41)."""
    if not fact.strip() or fact.splitlines() != [fact] or len(fact) > MAX_FACT_LENGTH:
        raise ValueError(f"a fact is one line of at most {MAX_FACT_LENGTH} characters")
    # Format characters display as nothing on GitHub yet reach every later session.
    if any(unicodedata.category(character) in ("Cc", "Cf") for character in fact):
        raise ValueError("a fact carries no invisible characters")
    if not SOURCE.fullmatch(source):
        raise ValueError(f"the source is #<issue or PR number>, got {source!r}")
    facts = [line for line in file_lines if line.startswith("- ")]
    if any(line_fact(line) == fact for line in facts):
        raise ValueError("that fact is already remembered")
    kept = file_lines[:-1] if file_lines and not file_lines[-1] else file_lines
    return kept + [f"- {fact} ({today.isoformat()}, {source})", ""]


def removed(file_lines, fact):
    """Returns the file's lines without the one line the name holds: a line equal to it, or a
    `- ` line it equals without the `- ` or without the date and source too. A name no line or
    several lines hold is refused. Every other line stays as written."""
    if not fact.strip():
        raise ValueError("name the fact or line to remove")
    matches = [index for index, line in enumerate(file_lines)
               if line == fact or (line.startswith("- ") and fact in (line[2:], line_fact(line)))]
    if not matches:
        raise ValueError(f"no remembered line holds {fact!r}")
    if len(matches) > 1:
        raise ValueError(f"{len(matches)} lines hold {fact!r}: paste the whole line")
    kept = file_lines[:matches[0]] + file_lines[matches[0] + 1:]
    return kept


def fetch_whole_branch():
    """Fetches the memory branch with all its commits and returns its tip, or None while it does
    not exist. A clone that took every branch at a depth holds it cut, and the history would date
    every line alive at the cut to the cut's day; only this branch is deepened, since lifting the
    clone's every cut would download the whole repository."""
    tip = fetch_branch_tip("origin", MEMORY_BRANCH)
    cuts = Path(git("rev-parse", "--git-path", "shallow"))
    if tip is None or not cuts.exists():
        return tip
    if set(cuts.read_text().split()) & set(git("rev-list", tip).split()):
        tracking_ref = f"refs/remotes/origin/{MEMORY_BRANCH}"
        git("fetch", "--quiet", "--no-tags", "--shallow-since=2000-01-01", "origin",
            f"+refs/heads/{MEMORY_BRANCH}:{tracking_ref}")
        tip = git("rev-parse", tracking_ref)
    return tip


def history(tip):
    """Returns every fact line the file ever held as (day written, day removed or None, line),
    oldest first, from the branch's commits: a merge or a drop leaves the file without the lines
    it replaced, and only this shows how often sessions wrote the same lesson. A line written
    again after its removal is listed once per stay."""
    if tip is None:
        return []
    # One log of the file's own diffs, without context lines: a show per commit takes far longer
    # on a branch that gains a commit per remembered fact. The flags keep a person's git
    # configuration (colors, an external diff, a hidden root commit) out of what is parsed.
    # Run from the repository's root, where the file's path is its name whatever directory the
    # command ran in.
    log = git("-C", git("rev-parse", "--show-toplevel"), "-c", "log.showRoot=true", "log",
              "--reverse", "--format=commit %as", "--unified=0", "--no-color", "--no-ext-diff",
              "--no-textconv", "--no-renames", tip, "--", MEMORY_FILE)
    stays, open_stays = [], {}
    # A commit's rows begin at a line the format wrote; a fact holding "commit " never starts one.
    for commit in ("\n" + log).split("\ncommit ")[1:]:
        day, *rows = commit.split("\n")
        left = {row[1:] for row in rows if row.startswith("-- ")}
        written = {row[1:] for row in rows if row.startswith("+- ")}
        # A line that only moved, or whose line ending changed, shows as both and stayed.
        for line in left - written:
            if line in open_stays:
                open_stays.pop(line)[1] = day
        # Sorted, so lines one commit added come out in the same order on every run.
        for line in sorted(written - left):
            if line not in open_stays:
                open_stays[line] = [day, None, line]
                stays.append(open_stays[line])
    return [tuple(stay) for stay in stays]


def change_memory(apply, message, remote="origin"):
    """Applies a change to the file's lines on the branch's latest tip and pushes it."""
    def build(tip):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / MEMORY_FILE
            path.write_text("\n".join(apply(read_file(tip))))
            return commit_on_tip(tip, {MEMORY_FILE: path}, message)

    push_onto_branch(remote, MEMORY_BRANCH, build)


def main():
    """Runs the command-line interface."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="print the memory file as it is")
    add_parser = commands.add_parser("add", help="remember the fact on stdin")
    add_parser.add_argument("--source", required=True)
    commands.add_parser("remove", help="forget the fact on stdin")
    commands.add_parser("history", help="print every line the file ever held")
    arguments = parser.parse_args()
    fact = sys.stdin.read().removesuffix("\n") if arguments.command in ("add", "remove") else None

    try:
        if arguments.command == "show":
            print("\n".join(read_file(fetch_branch_tip("origin", MEMORY_BRANCH))))
        elif arguments.command == "history":
            for written, left, line in history(fetch_whole_branch()):
                print(f"{written} | {left or 'in memory'} | {line[2:]}")
        elif arguments.command == "add":
            today = date.today()
            # The message leaves the fact out, so a removed line does not live on in it.
            change_memory(lambda lines: added(lines, fact, arguments.source, today),
                          f"Remember a fact from {arguments.source}")
        else:
            change_memory(lambda lines: removed(lines, fact), "Forget a fact")
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
