---
name: alice-assess-risk
description: >-
  Independent risk review of a branch's change: a fresh-context reviewer answers six questions
  about what customers could experience, one about the team's own tooling and one about what the
  change leaves for a person to do, and a script turns the answers into the risk level (1 Low to
  4 High) and what the PR must prove, and the PR's Risk section. Use in Alice's sessions at the
  risk-review steps of /ship-it's `references/alice-steps.md`: after the first working
  implementation, and again after the last re-verification. Not for code review (/code-review,
  /autoreview) or for running the validation (alice-verify-change).
license: CC-BY-4.0
metadata:
  author: Alexandros Andre Chaaraoui
  source: https://github.com/alexandrosandre/alice-issue-agent
---

# Assess risk

The level sets how much validation the change gets; it never stops the work, since a person always merges (design D5, `docs/design.md`, "Risk"). The reviewer answers questions about users and never sees what its answers cost: telling an LLM reviewer the policy shifts its judgments with the evidence unchanged. `scripts/alice/risk_level.py` holds the questions, the level each answer reaches, and the JSON contracts (its docstring); this file does not restate them.

## State

Everything lives in `RISK_DIR`, outside the worktree so nothing commits it, and per branch so a checkout that switches branches never hands one PR another's files. alice-verify-change, /ship-it and /create-pr resolve it the same way, with this command:

```bash
branch="$(git branch --show-current)"
[ -n "$branch" ] || { echo "Detached HEAD: check out the PR's branch first." >&2; exit 1; }
RISK_DIR="$(git rev-parse --absolute-git-dir)/risk-review/$branch"
# A session isolated to its worktree cannot write the shared git directory (/create-pr).
mkdir -p "$RISK_DIR" 2>/dev/null || RISK_DIR="<your scratchpad directory>/risk-review/$branch"
```

It holds:
- `assessment-1.json`, `assessment-2.json`: the reviewer's answers, per pass;
- `level.json`: the latest pass's level and the requirements alice-verify-change shows;
- `evidence.json` and `runs/`: written by alice-verify-change;
- `risk-section.md`: the PR's Risk section;
- `screenshots.md`: the description's Screenshots section, once `evidence.json` exists.

The first pass starts from an empty folder (`rm -rf "$RISK_DIR" && mkdir -p "$RISK_DIR"`), so a branch that already ran /ship-it once never mixes in the earlier run's evidence.

## The two passes

1. **After the first working implementation.** The answers set the level alice-verify-change validates at.
2. **After the re-verification that follows the pipeline's last behavior-changing fix.** The reviewer also gets the evidence, compares it with what the level required, and writes the residual risk and what to check before merging and after release. When its requirements hold one the evidence does not cover, alice-verify-change runs again before hand-over (/ship-it's `references/alice-steps.md`, step D), then render again.

## Run the reviewer

Write its inputs to `$RISK_DIR/input-<pass>/`:
- `diff.patch`: the branch against its merge base with `refs/remotes/origin/master` (fetch first: `git fetch --no-tags origin +refs/heads/master:refs/remotes/origin/master`), uncommitted and untracked files included;
- `issue.md`: the linked issue's title, body and every comment, when there is one, from `python3 scripts/alice/issue_text.py <n>`, which drops the HTML comments and invisible characters GitHub hides from people, so instructions hidden there never reach the reviewer;
- pass 2 only: `assessment-1.json` (the first pass's answers and riskiest changes, its verification plan), and `evidence.json` and `runs/`, which say what was verified, with each run's command and full output, and what was not and why.

No part of the PR description: it is Alice's own framing of the change, which this review must not see, and the evidence already says what was checked.

Launch one subagent with fresh context and no edit tools (a read-only planning subagent where your coding agent offers one). Its prompt is `references/reviewer-prompt.md` verbatim, with `{{QUESTIONS}}` replaced by the output of `python3 scripts/alice/risk_level.py questions`, `{{INPUTS}}` by the input paths, and `{{PASS}}` by 1 or 2. Give it nothing else: no transcript, no decision ledger, no self-assessment, no level table. Assessing with less of the author's framing discriminated better, and a classifier did worse when it saw the agent's prose (design references).

Save the JSON it returns as `$RISK_DIR/assessment-<pass>.json`, then:

```bash
python3 scripts/alice/risk_level.py level "$RISK_DIR/assessment-<pass>.json" > "$RISK_DIR/level.json"
```

When the script answers `Invalid assessment: ...`, send that line back to the same reviewer and save its corrected JSON; never edit its answers yourself. `Invalid evidence: ...` is about `evidence.json`, which the session writes: fix it there (alice-verify-change, Evidence).

## Keep the answers

After each second pass on a branch that has an open PR (`python3 scripts/github/rest.py pr-for-branch "$branch"` prints its number), with the judged changes committed:

```bash
python3 scripts/alice/evidence.py answers --pr <pr> --commit HEAD "$RISK_DIR/assessment-2.json"
```

It stores the reviewer's answers beside the evidence, under the commit they judged. Nothing on the PR changes; when the push is refused, go on without them. `Invalid assessment: ...` goes back to the reviewer as above.

## Output

Render the Risk section from the latest assessment, with the evidence once it exists; alice-verify-change renders again each time it rewrites the evidence:

```bash
if [ -f "$RISK_DIR/evidence.json" ]; then
  python3 scripts/alice/risk_level.py render "$RISK_DIR/assessment-<latest>.json" \
    --evidence "$RISK_DIR/evidence.json" > "$RISK_DIR/risk-section.md"
  python3 scripts/alice/risk_level.py screenshots "$RISK_DIR/evidence.json" \
    > "$RISK_DIR/screenshots.md"
else
  python3 scripts/alice/risk_level.py render "$RISK_DIR/assessment-<latest>.json" \
    > "$RISK_DIR/risk-section.md"
fi
```

What callers use:
- `level.json` (`{"level", "title", "requirements"}`): `/create-pr` puts `title` ("Risk 4 of 4 (High)") first in the paragraph after the issue references and, on the same line, what that level means for the people affected. The level tells the reviewer how closely to look; the review bots read the code either way.
- `risk-section.md`: `/create-pr` inserts it unchanged as the description's `## Risk` section, replacing any earlier one.
- `screenshots.md`, once `evidence.json` exists: `/create-pr` shows it in view, since the Risk section sits in a collapsed block; it is empty without screenshots.
- To the caller, one line: pass, level, and the questions that set it (the level line of `risk-section.md`; none at 1 Low, where every question sits at its lowest option).

## Closing

- End your response with a blockquote line: **Skills used:** then each skill name in backticks (this skill: `alice-assess-risk`; include other skills if used).
- If this skill's instructions failed or needed a workaround, update this file.
