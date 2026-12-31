# Validate after release

Alice's check of one of her merged pull requests in production, once production has run it for the days its Risk section asks: whether it works as intended, whether its assumptions held, how it does on errors, latency and cost, and what was forgotten. She posts a short verdict on the issue, proposes a fix when something is critical, and takes the next step the pull request left her.

## Why it exists

The riskiest part of a change is what no test before the merge can show, and nobody goes back to look. The opinions:

- **A merge is not a deploy.** The wait counts from the first production deploy that contains the merge, and the check starts by confirming the change runs at all.
- **The session that built it checks it**, since it knows what the change rests on. When that session is gone, she recovers its decisions from the transcript.
- **Compare equal windows** before and after the deploy, on production data, read-only.
- **Critical means a developer would fix it now**: the reported problem persists, a regression, or a jump in latency or cost people would feel. That reopens the issue and gets a fix as a new PR. Everything else is listed for a person to schedule.
- **Don't fix what someone is already fixing.** She links their work and stops.

## How it fits

The sweep (`scripts/alice/sweep.py`) sends the Validation round for every Risk 4 of 4 PR, and for a lower one whose Risk section says it left her a next step (D47 in `docs/design.md`); the days come from the second pass of `alice-assess-risk`. The `alice` skill's rails hold throughout. The weekly `alice-learn-from-outcomes` pass reads the verdicts.

## To run it

A way for the sweep to read your production deploys (the `deploys-cli` placeholder in `scripts/alice/sweep.py`), read-only credentials for production data, monitoring and the cloud bill, and the [`alice-transcript-reader`](../../agents/) subagent.

The instructions are in [SKILL.md](SKILL.md).
