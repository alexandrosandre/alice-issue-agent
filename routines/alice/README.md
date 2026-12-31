# Alice routine

The cloud-agent routine behind Alice, the unattended issue agent. The sweep, which runs 2 minutes after each request to her, when one of her sessions ends a round, and every 10 minutes besides ([`workflows/alice-sweep.yml`](../../workflows/alice-sweep.yml), [`scripts/alice/sweep.py`](../../scripts/alice/sweep.py)), fires it to start a cloud session on an issue assigned to `alice-bot`, and sends the issue's later rounds (review comments, conflicts with master, answers, merges, checks after release) into that session while it can reach it; a restart, an unreachable session or a round after an unconfirmed start fires it again (design D38). Each session follows the [`alice`](../../skills/alice/SKILL.md) skill.

## Why a routine, and why this prompt

The prompt is deliberately short: it names who she is, what the payload means, which part of it to trust (only the sweep's fixed lines), and hands over to the skill. Everything that can change lives in the skill, which is versioned and reviewed with the code; the routine's saved prompt changes almost never.

| | |
| --- | --- |
| Platform | A Claude Code routine on Alice's own Claude account (D2), in a cloud environment of her own (D16) |
| Trigger | API only, from the sweep; no schedule. Later rounds arrive as messages in the session, sent with a sign-in of the account (`scripts/alice/sign-in-claude.sh`) |
| Model | The strongest available model, set on every account's routine: a routine left on the platform's default decides it silently (D45) |
| Connectors | None (D26) |
| Generates | A ready pull request with review requested, or findings and questions on the issue; after the release of a Risk 4 of 4 PR, or of one that left her a next step, a verdict on how it does in production (D47) |
| Source | [PROMPT.md](PROMPT.md) (the routine's instructions, verbatim) |

## Installing it

Signed in to claude.ai as Alice: create a Claude Code routine named `Alice` with [PROMPT.md](PROMPT.md) as its instructions, the model set explicitly (D45), your repository, Alice's cloud environment, no connectors, the platform's own PR auto-fix off (D38 rejects it: it wakes on bots' comments too and skips the quiet period), and an API trigger. Store the trigger's URL and token as the repository secrets `ALICE_ROUTINE_FIRE_URL` and `ALICE_ROUTINE_TOKEN`; the sweep starts sessions only once the repository variable `ALICE_SWEEP_ENABLED` is `true`, and triage assigns Alice only once `ALICE_AUTO_ASSIGN_ENABLED` is `true` too (D39). Then run `scripts/alice/sign-in-claude.sh 1` so the sweep can send later rounds into the account's sessions, and again when a sweep run fails naming the account, which it does from three days before the sign-in ends.

Each further Alice account gets the same routine, its model included, with GitHub connected as `alice-bot`, its secrets suffixed `_2`, `_3`…, one line per secret in the sweep step of `workflows/alice-sweep.yml`, and its own sign-in (an account past the second also needs its email in `sign-in-claude.sh`). Add them in order: the sweep skips a routine whose secrets are empty, but numbers the sign-ins by position, so a gap would pair a routine with the next account's sign-in. The sweep starts sessions on the routines in turn, spreading her runs over the accounts' usage limits.

A failed sweep run means a person has something to fix, and its error names it:

- a routine that refuses a start for any reason but a limit: resume a paused routine, or re-create a revoked token and its secrets;
- a sign-in that is missing, refused, lost or about to end: run `sign-in-claude.sh <n>` again;
- the secret store refusing the sweep's access: replace its credential or restore its grant;
- `ALICE_REACTION_TOKEN` missing, refused or signed in as another login: signed in to GitHub as `alice-bot`, create a fine-grained token for your repository only, with Issues and Pull requests read and write, and store it as that secret. Until then the sweep marks the requests it hands her as the workflow's login.

An outage, a network failure or a runner without its tools only warns, since the next run may not meet it. So does a sweep that cannot read your production deploys: checks after release then wait.

To turn accounts off for a while without losing their setup, list their numbers in the repository variable `ALICE_ACCOUNTS_OFF`, such as `2,3` (account 1 is the one whose secrets have no suffix). The sweep then starts no session on them and signs none in, so their refusals fail no run; at least one account stays on. Only its own account can send into a session, so a round on an issue whose session belongs to an account turned off starts a new session: let running work finish before turning an account off. A round that stopped on an error there (`alice-interrupted`, below) stays marked and is tried again, each failed try failing the sweep's run, until the account is back on or its tries run out.

## Updating from her first public version

The sweep now records each round in the item's description, and it does not read the `<!-- alice-sweep:dispatch -->` comments the first version left. A round only an old comment records looks as if it never ran, so an @mention she already answered would count as new. Before updating, let her open work finish, then do both: merge or close her pull requests, or add `skip-alice` to them; and take `alice-bot` off the open issues that should not start again. On an issue closed before the update she does not answer an @mention: reopen it.

## When a usage limit stops her

When every routine refuses a start, the sweep undoes the item's claim, the run fails, and the next sweep tries again. When a session's turn ends on an API error instead, such as the account's usage limit, its StopFailure hook ([`scripts/alice/interrupted.py`](../../scripts/alice/interrupted.py)) labels the round's item `alice-interrupted`, for the errors that waiting or a request to carry on can clear. The sweep then takes the label off and asks the session to carry on, hourly at first and twice a day later, so the session picks up its round when the limit's window resets; meanwhile that account takes no new work and the others do. After too many stops or too many days, or when the session is gone, the item is marked `alice-stalled` with a comment saying why, and `alice-continue` or `alice-restart` starts her again.

## Her cloud environment

The cloud environment needs: no GitHub token of its own (so Claude Code's GitHub proxy acts as the account's connected GitHub user, `alice-bot`); read-only credentials for every data source; the test login for the two test accounts; the coding agent's built-in memory switched off (she keeps her own, D41); and a setup script that installs the local stack's dependencies, a headless browser, the session-sharing CLI, the git hooks (`scripts/alice/pre-push`, `scripts/alice/commit-msg`), the [`agents/`](../../agents/) subagent, the end-of-turn hook that uploads her transcript (`scripts/alice/transcripts.py hook`), and the StopFailure hook (`scripts/alice/interrupted.py`). Set `TRANSCRIPTS_DRIVE_FOLDER_ID` in it to the folder `EVIDENCE_FOLDER` names in `scripts/alice/shared_drive.py`, which is where her weekly pass looks for the transcripts: without the variable the hook uploads nothing. Copy the StopFailure hook out of the checkout, so a round on an older branch still has it, and upload the transcript of a turn that stopped this way too.
