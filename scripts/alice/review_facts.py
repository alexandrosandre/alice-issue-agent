"""Reads from the risk review's stored answers whether a pull request met the criteria of
design D53 (`docs/design.md`). Imported by the outcome ledger (ledger.py), which runs from
`master`; the session that wrote a change stores its review's answers with
`evidence.py answers` and runs nothing here, so it never sees what they amount to.

The criteria, all of which must hold:
  paths      no changed file, tests aside, is in an excluded area (EXCLUDED_AREAS)
  complete   nothing is left for a person to do (`left_to_person`), and no workflow change is
             handed to a person, which she may not push (D10) and the reviewer, who never sees
             the description, cannot know of: the description carries none, and the PR's final
             files hold no workflow file, which only a person can have added
  undo       reverting the change undoes everything (`undo`)
  schema     it changes no schema (`production_data`)
  told       it does not change what customers are sent, told or alerted about (`noise`)
  sensitive  it touches no authentication, billing or data isolation (`sensitive_ground`)
An answer the reviewer left unsettled between a harmless option and another one, or a missing
answer, is `unknown`, which does not hold. The answers that count are the ones stored for the
commit that was handed over: the PR's last commit before a person first acted on it, or before
it ended when nobody did, leaving out a person's own commits that the review never judged.
"""
import re
from datetime import datetime

FACTS_FILE = re.compile(r"^review-facts-\d{8}T\d{6}Z\.json$")
RECORDED_AT = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

# A path is excluded when a mistake there is not caught or undone by staging and a release a
# person starts, or when the change alters rules that people own (design D53). Checked against
# the files GitHub lists for the pull request, with this list as `master` holds it. TODO: these
# are examples; list your repository's paths.
EXCLUDED_AREAS = {
    "deploy and infrastructure": re.compile(
        r"^(deploy|infra)/|(^|/)\.github/|(^|/)Dockerfile[^/]*$|\.tf$"),
    "agent rules and permissions": re.compile(
        r"(^|/)(AGENTS|CLAUDE|GEMINI)(\.[\w-]+)?\.md$|(^|/)\.cursorrules$"
        r"|(^|/)\.claude/|(^|/)\.cursor/|(^|/)\.claude-plugin/|(^|/)\.mcp\.json$"),
    "the merge route": re.compile(
        r"^scripts/(alice|github|bob)/|^routines/"
        # Wherever they are installed: skills/, .claude/skills/, .agents/skills/.
        r"|(^|/)skills/(alice[^/]*|ship-it[^/]*|afk|lgtm|autoreview|create-pr"
        r"|contextual-review)/"),
}
# Where a description hands a workflow change to a person: a fenced block (the patch), or an
# item of one of its checklists (a step to take), that names a file under `.github/`. A
# description that only mentions such a file in its prose hands over nothing.
FENCED_BLOCK = re.compile(r"```.*?```", re.DOTALL)
CHECKLIST_ITEM = re.compile(r"^[ \t]*- \[.\].*$", re.MULTILINE)
# Workflows are never tests, whatever folder or name they carry; neither are rule files.
WORKFLOW_FOLDER = re.compile(r"(^|/)\.github/")
TEST_FILE = re.compile(
    r"(^|/)tests?/|(^|/)__tests__/|(^|/)test_[^/]*\.py$|\.(test|spec)\.[jt]sx?$")

# Accounts whose reviews and comments are no person's: the workflows' bot and the review bots.
# Any other account counts as a person acting, a bot included: a developer's own GitHub App
# speaks for that developer, and a bot nobody listed here is read as a person, which keeps a
# pull request for one. TODO: add your own review bots' logins.
AUTOMATION_LOGINS = {"github-actions[bot]", "dependabot[bot]", "bob-reviewer[bot]"}

HOLDS = "holds"
FAILS = "fails"
UNKNOWN = "unknown"
# Per criterion, the question that settles it and the options under which it holds.
ANSWERED_CRITERIA = {
    "complete": ("left_to_person", {"nothing"}),
    "undo": ("undo", {"revert_restores"}),
    "schema": ("production_data", {"none", "read", "written"}),
    "told": ("noise", {"no"}),
    "sensitive": ("sensitive_ground", {"none", "ingestion", "public_clients"}),
}

STRAIGHT = "straight"
REACTED = "reacted"
CLOSED = "closed"
PLAIN_APPROVALS = {"lgtm", "looks good", "looks good to me", "approved", "ok", "👍"}


def excluded_files(files):
    """Returns the changed files that sit in an excluded area, as {path: area}; test files are
    left out, wherever they live."""
    excluded = {}
    for path in files:
        never_a_test = (EXCLUDED_AREAS["agent rules and permissions"].search(path)
                        or WORKFLOW_FOLDER.search(path))
        if TEST_FILE.search(path) and not never_a_test:
            continue
        for area, pattern in EXCLUDED_AREAS.items():
            if pattern.search(path):
                excluded[path] = area
                break
    return excluded


def answered_criterion(answers, question, harmless):
    """Whether one criterion holds by the reviewer's answer to its question."""
    entry = answers.get(question)
    if not isinstance(entry, dict) or "answer" not in entry:
        return UNKNOWN
    answer = entry["answer"]
    candidates = set(answer if isinstance(answer, list) else [answer])
    if candidates <= harmless:
        return HOLDS
    return UNKNOWN if candidates & harmless else FAILS


def criteria(answers, files, workflow_change_left):
    """Returns each criterion's result for one stored set of answers and the files the judged
    commit changes; `files` is None when they could not be listed, which leaves `paths`
    unknown. `workflow_change_left` says a workflow change was handed to a person."""
    if files is None:
        results = {"paths": UNKNOWN}
    else:
        results = {"paths": FAILS if excluded_files(files) else HOLDS}
    for name, (question, harmless) in ANSWERED_CRITERIA.items():
        results[name] = answered_criterion(answers, question, harmless)
    if workflow_change_left:
        results["complete"] = FAILS
    return results


def leaves_workflow_change(description):
    """Whether the description hands a person a change to a workflow file to apply."""
    description = (description or "").replace("\r\n", "\n")
    handed_over = FENCED_BLOCK.findall(description) + CHECKLIST_ITEM.findall(description)
    return any(".github/" in text for text in handed_over)


def qualifies(results):
    """Whether every criterion holds."""
    return all(result == HOLDS for result in results.values())


def is_record(stored, path):
    """Whether the file stored at `path` is one `evidence.py answers` writes for that PR, commit
    and time; anyone who can push to the evidence branch can put a file there. The answers are held
    only to their shape, not to today's questions, so a change to the questions leaves an earlier
    record readable and its missing answers unknown."""
    if not isinstance(stored, dict) or not isinstance(stored.get("answers"), dict):
        return False
    recorded_at = stored.get("recorded_at")
    if not isinstance(recorded_at, str) or not RECORDED_AT.match(recorded_at):
        return False
    written_as = (f"pr-{stored.get('pr')}/{stored.get('commit')}/review-facts-"
                  f"{recorded_at.replace('-', '').replace(':', '')}.json")
    if written_as != path:
        return False
    for entry in stored["answers"].values():
        answer = entry.get("answer") if isinstance(entry, dict) else None
        options = answer if isinstance(answer, list) else [answer]
        if not options or not all(isinstance(option, str) for option in options):
            return False
    return True


def handed_over_commit(commits, until, agent, judged):
    """Returns the commit that was handed over: the PR's last one by `until` (a person's first
    event, or the PR's end; the last of all while `until` is None), stepping back over a
    person's own commits that hold no stored answers; None when there was none by then.
    `commits` is GitHub's list for the PR, oldest first, and `judged` the commits with answers.

    When a reviewer's first act is a fix, `until` is that fix's own time, and what was handed
    over is what came before it. A merge of master a person made is stepped over the same way,
    unless her review ran on it afterwards, which makes it what she handed over."""
    in_time = [commit for commit in commits
               if until is None or commit["commit"]["committer"]["date"] <= until]
    while in_time and in_time[-1]["sha"] not in judged and is_person(
            in_time[-1].get("author"), agent):
        in_time.pop()
    return in_time[-1]["sha"] if in_time else None


def handed_over_facts(records, commit, until):
    """Returns the answers that judged the commit handed over, and how many were stored for it
    by `until` (more than one means the review was repeated on it): the latest of them.
    (None, 0) when none was stored for that commit by then, as after a push that followed the
    last review."""
    in_time = sorted(
        (record for record in records
         if record["commit"] == commit and (until is None or record["recorded_at"] <= until)),
        key=lambda record: record["recorded_at"])
    return (in_time[-1] if in_time else None), len(in_time)


def is_person(user, agent):
    """Whether a GitHub account counts as a person other than the agent: any but the agent and
    the automations (AUTOMATION_LOGINS). A deleted account, or a commit GitHub could not tie
    to one, does not."""
    return bool(user) and user["login"] != agent and user["login"] not in AUTOMATION_LOGINS


def approval_words(text, agent):
    """A review's or comment's text without the mention of the agent and closing punctuation."""
    return (text or "").replace(f"@{agent}", "").strip().strip(".!").strip().lower()


def is_plain_approval(text, agent):
    """Whether a review or comment says it approves and nothing else."""
    return approval_words(text, agent) in PLAIN_APPROVALS


def first_person_event(reviews, review_comments, comments, commits, agent, ended_at=None):
    """The first thing a person did on the PR before it was merged or closed (`ended_at`), as
    (when, whether it only approved), or None when nobody acted by then.

    A person merging master into the branch is not an event, a comment that only approves
    counts as the approval it is, and what people wrote after the PR ended says nothing about
    how it was first received.
    """
    events = []
    for review in reviews:
        if not is_person(review.get("user"), agent) or not review.get("submitted_at"):
            continue
        body = (review.get("body") or "").strip()
        # Each inline comment also files an empty commented review, which the comment itself
        # already counts.
        if review["state"] == "COMMENTED" and not body:
            continue
        # A change request is never plain; an approval is when it says nothing more, and a
        # comment must say it approves, since it has no approving state of its own.
        if review["state"] == "APPROVED":
            plain = not approval_words(body, agent) or is_plain_approval(body, agent)
        else:
            plain = review["state"] == "COMMENTED" and is_plain_approval(body, agent)
        events.append((review["submitted_at"], plain))
    events += [(comment["created_at"], False) for comment in review_comments
               if is_person(comment.get("user"), agent)]
    for comment in comments:
        if is_person(comment.get("user"), agent):
            events.append((comment["created_at"], is_plain_approval(comment.get("body"), agent)))
    events += [(commit["commit"]["committer"]["date"], False) for commit in commits
               if len(commit.get("parents", [])) < 2 and is_person(commit.get("author"), agent)]
    def moment(when):
        return datetime.fromisoformat(when.replace("Z", "+00:00"))

    if ended_at:
        events = [event for event in events if moment(event[0]) <= moment(ended_at)]
    if not events:
        return None
    # At the same moment a comment wins over an approval: a review created with its inline
    # comments in one request carries their time.
    return min(events, key=lambda event: (moment(event[0]), event[1]))


def first_reaction(pull_request, first_event):
    """What people first did with the PR, from its `first_person_event`: `straight` (a plain
    approval, or merged with no word), `reacted` (a comment, a question, a change request or a
    commit of their own came first), `closed` (closed unmerged with no word), or None while
    nobody has acted."""
    if first_event:
        return STRAIGHT if first_event[1] else REACTED
    if pull_request.get("merged_at"):
        return STRAIGHT
    return CLOSED if pull_request["state"] == "closed" else None
