#!/usr/bin/env python3
"""Prints an issue and its comments as a person sees them on GitHub; for a pull request, also its
reviews and inline review comments, where reviewers record most decisions, in time order.

  issue_text.py <issue or pull request number>

HTML comments and invisible format characters (zero-width, bidirectional and Unicode tag
characters) never show on GitHub, yet reach an agent that reads the raw body, so instructions
can hide there. The text comes from GitHub's own HTML rendering (`body_html`), which leaves hidden
comments out wherever Markdown puts them, with each link's address after its text and the format
characters removed; a last line counts what was left out and where, without quoting it. The
repository comes from GH_REPO (owner/name).
"""
import html
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "github"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from rounds import without_record
# pylint: disable-next=wrong-import-position
from utils import FULL_BODIES, clean, gh, pages, without_workflow_markers


def login(item: dict) -> str:
    """Who wrote an issue, comment or review; GitHub sends no user once they deleted their
    account."""
    return item["user"]["login"] if item["user"] else "a deleted account"


def render(issue: dict, comments: list[dict]) -> str:
    """The issue and its comments as text, ending with what was left out, if anything."""
    removed: list[str] = []

    # A title is plain text, so GitHub shows it as written.
    title = clean(issue["title"], html.escape(issue["title"]), "title", removed)
    # A pull request's `closed` covers both merged and abandoned, which the reader needs apart.
    merged = "pull_request" in issue and issue["pull_request"]["merged_at"]
    state = "merged" if merged else issue["state"]
    parts = [f"# #{issue['number']} {title}",
             f"Opened by {login(issue)} on {issue['created_at']}, {state}.",
             # The sweep's round record is exempt: its lines hold no free text (rounds.py).
             clean(without_record(issue["body"]), issue["body_html"], "body", removed)]
    for comment in comments:
        author = login(comment)
        when = comment["created_at"]
        # A review comment's heading holds the file path, which the PR's author chose.
        heading = comment.get("heading", "Comment")
        heading = clean(heading, html.escape(heading), f"heading of {author}'s item on {when}",
                        removed)
        where = f"{heading[:1].lower()}{heading[1:]} by {author} on {when}"
        # Only the workflows' own tags are exempt: one anyone else writes is hidden text.
        raw = without_workflow_markers(author, comment["body"])
        parts += [f"## {heading} by {author} on {when}",
                  clean(raw, comment["body_html"], where, removed)]
    if removed:
        parts.append("Removed, as GitHub does not show it: " + "; ".join(removed) + ".")
    return "\n\n".join(parts)


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        sys.exit(__doc__)
    repository = os.environ.get("GH_REPO", "example-org/monorepo")
    number = sys.argv[1]
    issue = json.loads(gh(["api", "-H", FULL_BODIES, f"repos/{repository}/issues/{number}"]))
    comments = pages(f"repos/{repository}/issues/{number}/comments")
    if "pull_request" in issue:
        for review in pages(f"repos/{repository}/pulls/{number}/reviews"):
            # A pending review, which only its author sees, comes without `submitted_at`; each
            # inline reply also files an empty commented review, which carries nothing.
            empty_comment = review["state"] == "COMMENTED" and not (review["body"] or "").strip()
            if review.get("submitted_at") and not empty_comment:
                comments.append(review | {"created_at": review["submitted_at"],
                                          "heading": f"Review ({review['state']})"})
        inlines = pages(f"repos/{repository}/pulls/{number}/comments")
        for inline in inlines:
            if inline["line"]:
                location = f"{inline['path']}:{inline['line']}"
            elif inline["original_line"]:
                location = f"{inline['path']} (outdated, was line {inline['original_line']})"
            else:
                location = inline["path"]
            comments.append(inline | {"heading": f"Review comment on {location}"})
        comments.sort(key=lambda comment: comment["created_at"])
    print(render(issue, comments))


if __name__ == "__main__":
    main()
