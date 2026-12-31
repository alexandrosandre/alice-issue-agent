# Workflows

The two GitHub Actions workflows that start Alice. They go in `.github/workflows/` of the repository she works on.

| Workflow | What it does |
| --- | --- |
| [`alice-sweep.yml`](alice-sweep.yml) | Runs [`scripts/alice/sweep.py`](../scripts/alice/sweep.py) every 10 minutes and on dispatch. Only `master`'s code runs with the write token and the routine secrets; scheduled and nudged runs write only while the repository variable `ALICE_SWEEP_ENABLED` is `true`, and a manual dispatch is a dry run unless unchecked. A concurrency group keeps sweeps from overlapping, since two could claim the same issue. |
| [`alice-nudge.yml`](alice-nudge.yml) | Waits out the quiet period after a person's activity on an issue assigned to her or on her PR (assignment, label, edit, comment, review, an @mention of `@alice-bot`) or after triage finishes, then dispatches `master`'s sweep. When one of her own sessions ends a round, it dispatches at once, since that frees a place for a round that was waiting. It holds no secret: it only dispatches. |

## Why two workflows

The schedule alone was too slow: GitHub runs scheduled workflows late, often by many minutes, so a request could wait half an hour. Starting the sweep from the event itself would run it before the person finished typing. The nudge waits 100 seconds after every event, a little less than the sweep's 2-minute quiet period, so the time a runner takes to start overlaps the wait and the sweep's first read still finds the quiet period over. On her PRs it dispatches a first sweep after 40 seconds and a second one 60 seconds later: a review-comment round may start a minute early, since her session reads the PR again itself. There is no debounce: the sweep after the last event finds the item quiet, the sweep's concurrency group folds the dispatches into one run, and the 10-minute schedule stays as the fallback. A test in [`scripts/tests/test_sweep.py`](../scripts/tests/test_sweep.py) holds the nudge's waits and the sweep's quiet period together.

## Why the sweep runs in Actions, not in her session

The sweep reads the records that decide what Alice may do: who assigned her, who added `alice-continue`, who approved. An approval gate holds only if the agent cannot write the records it reads, so the gate runs outside her session, with its own token, and counts only people's changes.

## To wire it up

- Secrets: `ALICE_ROUTINE_FIRE_URL` and `ALICE_ROUTINE_TOKEN` (and `_2`, `_3`… per extra account), the credential for the sweep's access to the secret store and to production's deploys (`ALICE_SWEEP_SECRETS_ACCESS`), which no pull-request workflow may load, and `ALICE_REACTION_TOKEN`, a fine-grained token of `alice-bot`'s for the 🚀 the sweep adds to each request it hands her.
- Variables: `ALICE_SWEEP_ENABLED`, and `ALICE_AUTO_ASSIGN_ENABLED` for the triage step. `ALICE_ACCOUNTS_OFF` lists the accounts to leave out for now, such as `2`.
- Variables for the self-merge trial ([`scripts/alice/judy.py`](../scripts/alice/judy.py)): `ALICE_SELF_MERGE` is `off`, `shadow` (the same as unset: it records what she would merge and merges nothing) or `on`, and `ALICE_SELF_MERGE_MAX_RISK` is the highest risk level she may merge, 1 to 4, 4 when unset. Its rules need [Bob's review workflow](https://github.com/alexandrosandre/bob-review-agent), or another reviewer you name in `judy.py`, and the sweep's read permissions on checks, statuses and actions.
- Your own issue-triage workflow, which is not shipped here: it labels new issues and runs [`scripts/alice/assign_by_type.py`](../scripts/alice/assign_by_type.py) as its last step. Put its name in `alice-nudge.yml`'s `workflow_run` trigger (marked `TODO`). [`ci-agents/issue-triage`](https://github.com/alexandrosandre/agentic-engineering/tree/main/ci-agents/issue-triage) in the companion repository is an example.
- The `TODO` step in `alice-sweep.yml` that gives the sweep its secret-store access and its read of production's deploys. Without the deploys, validation rounds wait; without the secret store, every round starts a new session.
- A push ruleset restricting `.github/workflows/**` and `.github/actions/**` to people, so Alice's user cannot change these files, and a CI job that runs `scripts/tests` on the PRs that change them.
- Rename `master` if your default branch is named otherwise, and keep every third-party action pinned to a commit SHA.
