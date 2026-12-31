# Create PR

Opens a draft PR, or refreshes an open one in place, with the project's title convention and a description in a fixed shape: an opening in plain words (what changes, why, your decisions, side effects, and checklists of what to do before and after merging), then the implementation and the evidence for the code reviewers.

## Why it exists

A PR description is read cold, by people and by review bots, and becomes the squash commit. It has two readers: a teammate who does not read code decides whether the team wants the change and its risks, and the code reviewers judge whether it is correct. Written for both, in that order, the teammate never digs through the reviewers' material. The skill regenerates every diff-derived section on each refresh so stale migration or deploy text never survives, and writes generated text through files so the shell never expands it.

## How it fits

`/ship-it` runs it. In Alice's PRs it opens with the risk level and what it means for the people affected, and carries the Risk section, the preview and recording lines, and the ask-live link that her steps leave in `RISK_DIR`.

## To run it

Your repository's PR title regex and scopes; `scripts/github/rest.py`.

## Canonical home

This is a vendored copy, kept here so Alice is self-standing. The canonical version, used by developers in their own sessions, lives in https://github.com/alexandrosandre/agentic-engineering (`skills/create-pr`). The copy differs only where Alice needs it to.

The instructions are in [SKILL.md](SKILL.md).
