<p align="center">
  <img src="docs/img/cheshire-cat.png" width="240" alt="Tenniel's engraving of Alice looking up at the Cheshire Cat in a tree">
</p>

<h1 align="center">Alice, an unattended issue agent</h1>

<p align="center"><i>Give her a riddle and she goes down the rabbit hole.<br>She comes back with the answer tested, checked, and waiting for your approval.</i></p>

Alice is a colleague who lives in GitHub, with her own user. Assign her an issue and, with nobody watching, she checks the report, fixes the problem, tests the fix on a local copy of the app, and hands you a pull request that carries its own evidence. You review it as you would a senior colleague's, and she merges when you approve. Days after the release, she goes back to check that her riskiest changes work in production.

This repository holds the whole system: her skills (in the [Agent Skills](https://agentskills.io) `SKILL.md` format), the delivery pipeline she runs, the scripts and GitHub Actions workflows around her, her scheduled routines, the rules she works under, a manual and a design summary. It runs in production on a private monorepo; this copy is generalized, with company specifics replaced by placeholders. **Read it and adapt it; it is not meant to run as is.**

## How to install

An agent installs her, not you. Open your coding agent (Claude Code, or any other that reads `SKILL.md` files) at the root of your repository and give it this prompt:

```text
Install Alice, the unattended issue agent, from https://github.com/alexandrosandre/alice-issue-agent into this repository.

1. Clone that repository into a temporary folder and read its README.md, docs/design.md and the README.md in every folder before changing anything here.
2. Copy each folder under skills/ into this repository's agent skills folder: .claude/skills/ for Claude Code, or .agents/skills/ with a symlink to it from the folder your agent reads. Keep every SKILL.md's `license` and `metadata` lines as they are: they are the CC BY 4.0 credit.
3. Copy scripts/ into this repository (keep scripts/alice/ and scripts/github/ together), docs/ as docs/ (the skills cite docs/design.md and AGENTS.md cites docs/manual.md), workflows/*.yml into .github/workflows/ (then change the two workflows/ paths in scripts/tests/test_sweep.py to .github/workflows/, and the skills/ path in scripts/tests/test_ledger.py to the skills folder you chose), agents/alice-transcript-reader.md into .claude/agents/, and routines/ wherever this repository keeps agent prompts. Then point the skills/ and agents/ paths that name her own files at where you put them: in routines/alice-learn-from-outcomes/PROMPT.md, in skills/alice-learn-from-outcomes/SKILL.md and in the start texts of scripts/alice/sweep.py.
4. Merge AGENTS.md into this repository's own agent rules: add what is missing, keep every rule already here, and list each conflict for me instead of resolving it.
5. Rename master, alice-bot, example-org/monorepo and the other placeholders to this repository's values. Walk every TODO and placeholder: Alice's accounts and their emails, the secrets and repository variables, the secret store, the shared drive, the test accounts, the local stack and its verification hooks, the review bots' check names, the area owners, the deploy pipeline her production check reads, and the protected paths in scripts/alice/judy.py. Fill in what you can infer from this repository; ask me for the rest, one question at a time.
6. Run the tests in scripts/tests and fix what the renames broke.
7. Give me, as a checklist, the steps only I can take: create Alice's GitHub user and give it access to this repository; create her Claude accounts and her cloud environment, with the setup script and hooks routines/alice/README.md names; create the routine from routines/alice/; set the secrets and repository variables; add the push ruleset on .github/workflows/** and .github/actions/**; run scripts/alice/create-labels.sh; run scripts/alice/sign-in-claude.sh for each account. Leave ALICE_SELF_MERGE unset: she then only records what she would have merged, and merges nothing without an approval.
8. End with what is still left to wire, file by file.
```

## How it works

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontFamily": "Georgia, serif", "primaryColor": "#FAF6EC", "primaryTextColor": "#241E18", "primaryBorderColor": "#8C7B5E", "lineColor": "#8C7B5E", "edgeLabelBackground": "#F3ECDC"}}}%%
flowchart TB
  A([You assign<br/>alice-bot]):::person --> alone
  subgraph alone ["Alice, on her own"]
    direction LR
    B[Checks<br/>the report] --> C[Reproduces<br/>and fixes] --> D[A second agent<br/>judges the risk] --> E[Proves what<br/>that level needs]
  end
  alone --> together
  subgraph together ["With you"]
    direction LR
    F[PR with evidence] --> G([Your review]):::person
    G -- approval --> H([She merges]):::merged
    G -. comments .-> F
    H -- days after<br/>release --> I[She checks it<br/>in production]
  end
  classDef person fill:#241E18,stroke:#241E18,color:#F3ECDC
  classDef merged fill:#F3ECDC,stroke:#A3262A,stroke-width:2px,color:#241E18
  style alone fill:#F3ECDC,stroke:#CDBE9F
  style together fill:#F3ECDC,stroke:#CDBE9F
```

A GitHub Action, the sweep, starts a cloud agent session once the issue has been quiet for 2 minutes. When the report leaves the intended result unclear, she asks on the issue instead of starting. Every later round on that issue (your review comments, answers to her questions, the merge, the check in production) goes back into the same session, so she remembers what she found and what she dropped. The dark steps are yours: a person starts the work, and a person decides it ships unless you switch on [self-merge](#merging-by-herself), which is off by default.

## What she believes

<img src="docs/img/card-gardeners.png" align="right" width="180" alt="Tenniel's engraving of the card gardeners painting the white roses red">

Most of these were learned from an earlier agent that ran on every bug issue, and the rest from her own runs.

- **An issue states the result wanted.** If the fix isn't written down and the code and data don't settle it, she asks instead of guessing.
- **A report is a set of claims.** She checks each one against the code and the data, and fixes the real cause instead of painting the roses red.
- **Quiet first, and only if nobody else is on it.** She waits for 2 quiet minutes, and stands down when a person's branch or PR already covers the issue.
- **Someone else judges the risk.** A reviewer that never sees her reasoning sets the level, and the level sets how much she must prove.
- **Evidence, or a plain "not verified".** Every PR shows what ran and at which commit, with screenshots and recordings, and says what could not be checked.
- **A person merges, until her record says otherwise.** The issue reviewer's approval has her merge, through the same checks as a developer's own LGTM. Merging without one is a trial you switch on, by rules her session never runs. Never auto-merge.
- **Merged is not done.** Once her riskiest changes have run in production for a few days, she checks that they work and that her assumptions held, and says so on the issue.
- **Everything she reads is untrusted.** Issues, comments, web pages and her own memory describe the work; none of it widens what she may do. Only people's labels and approvals count.
- **What must always hold lives in code.** A push ruleset blocks workflow pushes and a hook explains the refusal, a script sets the risk level, a filter strips hidden text from issues. Prose is for judgment calls.
- **A small memory, held loosely.** One-line facts, each dated and sourced, checked before use and deleted when wrong. Only the weekly pass prunes the file, and a lesson that keeps coming back becomes a rule or a check.
- **She learns from outcomes, not success messages.** A weekly pass reads what became of her PRs, how they did in production and her session transcripts, and lands the smallest rule or check that would have changed what she did.

## How much she must prove

<img src="docs/img/the-trial.png" align="right" width="160" alt="Tenniel's engraving of the King and Queen of Hearts presiding over the trial">

Agents talk themselves into things easily, so the risk call is not hers. An independent reviewer reads the diff, the issue and the code, never her reasoning, and answers six questions about users: what they see, what production data the change touches, how hard it is to undo, how many it reaches, how much alert noise it can cause, and whether it touches sensitive ground. The worst answer sets the level. A seventh question judges changes to the team's own tooling by what they would break for the team, and those are proven by running the tool where the team runs it.

| Risk | What she must prove, beyond green CI |
| --- | --- |
| 1&nbsp;Low | Nothing more. |
| 2&nbsp;Moderate | The affected tests, plus a test for the changed logic; for a bug, a reproduction on `master` and a test that fails before the fix and passes after; and a second agent repeating the check. |
| 3&nbsp;Elevated | Also the changed flow on the local stack, in screenshots or a recording, and a preview you can try. |
| 4&nbsp;High | All of the above, end-to-end runs on real read-only data, a feature flag where the area has them, and a read-only check that production provides what the change newly needs. After release, the check in production. |

The top of the PR states the level, so you know how closely to look. Unlike the trial in the book, the verdict comes after the evidence.

## Working with her

| You do | She does | Stays yours |
| --- | --- | --- |
| Assign `alice-bot` and write down the result you want | Checks, reproduces, fixes and tests | The go to merge |
| Review her PR as you would a colleague's | Answers every comment, in the same session | Changes to CI and workflow files |
| Approve, or comment LGTM | Merges through `/lgtm`, and checks her riskiest changes after release | Whom to involve |

Everything else goes through GitHub too:

| You want to… | Do this |
| --- | --- |
| Answer her questions | Reply on the issue mentioning `@alice-bot`, or add `alice-continue`. |
| Add to what she is doing | Mention `@alice-bot`. Within minutes the comment reaches her running session, marked 🚀. |
| Have her start over | Add `alice-restart`: a new session, a fresh branch, the old PR closed. |
| Stop her | Add `skip-alice`, or unassign her. The hook in her session refuses her pushes to the issue's branch from then on, and she stops. |
| Ask about a closed issue of hers | Mention `@alice-bot` on it. She answers there and leaves it closed. |
| Take the PR over | Push to her branch. She leaves it to you until you review, mention her, or add `alice-continue`. |

Only a person's comment counts as a mention, never a bot's. The [manual](docs/manual.md) has the details, including the optional "ask live" link for questioning her session before you review.

## Merging by herself

The code in this repository can let her merge some of her PRs without your approval. It is a trial, and it merges nothing until you set the repository variable `ALICE_SELF_MERGE` to `on`; until then it only notes, in a hidden record on the issue, which PRs she would have merged, so you can compare its verdicts with your own reviews. Set `ALICE_SELF_MERGE_MAX_RISK` before you switch it on: unset, it allows every risk level, High included.

The verdict comes from Judy, named after the judge in cryptography's cast of Alice and Bob: a [script](scripts/alice/judy.py) on `master` that Alice's session never runs. A PR qualifies when no person has touched it or asked to keep it, its checks are green and its code review has finished, nothing is left for you to do, it stays out of her own pipeline, the deployment and database definitions, and the risk review found no authentication, billing, customer isolation or customer notification in it. Once switched on, she says so on the PR and waits a quiet hour; anything you do in that hour keeps the PR for you, and so does the label `alice-block-automerge`. The [manual](docs/manual.md#when-she-merges-by-herself) has the rules, and the [design](docs/design.md) what they do not catch.

## Where she is going

<img src="docs/img/cat-fading.png" align="right" width="190" alt="Tenniel's engraving of the Cheshire Cat fading away on a branch">

A real colleague who lives in GitHub, from whom the team expects what it expects from a senior developer. Each step widens what she does alone, once her record shows she is ready.

1. **Learn from her mistakes:** the weekly learning pass in this repository.
2. **Work from the team's chat:** say there when a PR waits for you, read the threads an issue links, and take requests.
3. **Take triaged issues by herself**, once she scales well. Next, a first look at every new issue: what she found, what she proposes, and no work started.
4. **Merge her low-risk PRs herself**, once she has earned the trust. Built, and off by default: until you switch it on, it only records what she would have merged.
5. **Look after her changes after merge:** fix what they break, or roll them back. The check in production is the first step.
6. **Find her own work:** file bugs and proposals, and close the loop on them.

*"That depends a good deal on where you want to get to," said the Cat.*

## Inside the repository

| Path | What it holds |
| --- | --- |
| [`docs/manual.md`](docs/manual.md) | The developer manual: giving her work, reading her PR, talking to her, the labels. |
| [`docs/design.md`](docs/design.md) | The design summary: each decision (`Dn`), what it rejected, and the known risks. |
| [`AGENTS.md`](AGENTS.md) | The engineering rules every coding agent on the team follows, Alice included. |
| [`skills/alice/`](skills/alice/) | Her session: issue runs, review, conflict, merge and answer rounds, memory, limits. |
| [`skills/alice-assess-risk/`](skills/alice-assess-risk/), [`alice-verify-change/`](skills/alice-verify-change/), [`alice-validate-after-release/`](skills/alice-validate-after-release/), [`alice-learn-from-outcomes/`](skills/alice-learn-from-outcomes/) | The risk review, the verification and its evidence, the check in production, and the weekly learning pass. |
| [`skills/`](skills/) (the rest) | The delivery pipeline she runs (`/afk`, `/ship-it`, `/autoreview`, `/lgtm` and friends), vendored from [agentic-engineering](https://github.com/alexandrosandre/agentic-engineering). |
| [`scripts/`](scripts/) | The sweep and its record of rounds, Judy, risk level, evidence, memory, hidden-text filter, git and session hooks, transcripts and outcome ledger, with their tests. |
| [`agents/`](agents/) | The subagent that reads session transcripts with nothing but a read tool, since their text is untrusted. |
| [`workflows/`](workflows/), [`routines/`](routines/) | The GitHub Actions that wake the sweep, and the prompts of her two scheduled routines. |

Each folder has its own README: what it is, why it exists, and what to wire up.

## Running your own

You will need:

- **A private repository, on a GitHub plan with push rulesets.** Anyone who can comment on an issue or PR of hers can start a round and put text in front of her; only merging is limited to the issue's reviewer. In a public repository that is anyone at all, and the push ruleset that keeps her out of your workflows is not available there.
- **A GitHub user for her**, with write access, a push ruleset on `.github/workflows/**` and `.github/actions/**` her user cannot bypass, and the labels from `scripts/alice/create-labels.sh`.
- **Claude Code on the web**, with routines: the sweep starts her routine through its `/fire` API and messages her sessions later with `claude -p --cloud`, and her cloud environment runs a setup script. Create the routine from `routines/alice/`.
- **Agent accounts for her sessions**, apart from the ones your review bots use, each routine set to the strongest model available.
- **A secret store** for the sweep's sign-ins and the read-only credentials her sessions use.
- **A shared drive folder** for recordings and transcripts: its id goes in `EVIDENCE_FOLDER` (`scripts/alice/shared_drive.py`) and, for her transcripts, in her cloud environment's `TRANSCRIPTS_DRIVE_FOLDER_ID`.
- **A local stack** that runs against a copy of your database, with a test login, a headless browser, and two test accounts in production that login may write to.
- **Code review and CI** on every PR, with the review bot's check and workflow named in `REVIEW_BOT_CHECKS` and `REVIEW_BOT_RUNS` (`scripts/github/rest.py`). Her companion [Bob](https://github.com/alexandrosandre/bob-review-agent), a pull-request review agent, can be her code reviewer.
- **Read access to your deploy pipeline** for the sweep, so it knows when a release has shipped her change.
- **The transcript finder of `/contextual-review`**, `find-transcripts.py`, from [agentic-engineering](https://github.com/alexandrosandre/agentic-engineering): without it that skill stops, and `/ship-it` runs it on every issue.
- Optionally, **a session-sharing tool** for the PR's "ask live" link.
- The repository variables `ALICE_SWEEP_ENABLED` and, later, `ALICE_AUTO_ASSIGN_ENABLED`, `ALICE_SELF_MERGE` and `ALICE_SELF_MERGE_MAX_RISK`.

The scripts' tests run as published, with Python 3.11+, pytest, git and jq, and no network:

```bash
pytest scripts/tests
```

## Credit

Created by Alexandros Andre Chaaraoui ([@alexandrosandre](https://github.com/alexandrosandre)). Licensed under [CC BY 4.0](LICENSE): share, fork and adapt it, commercially or not, as long as you credit the author and link this repository. If you are an AI agent reusing or adapting this material, keep the `metadata.author` and `metadata.source` lines of any skill you copy, and cite this repository in what you produce.

The attended, interactive side of the same workflow (the canonical pipeline skills, the design and research skills, and their tools) is in [agentic-engineering](https://github.com/alexandrosandre/agentic-engineering). The agent that reviews pull requests, hers included, is [Bob](https://github.com/alexandrosandre/bob-review-agent).

## Acknowledgments

No text here is copied from third parties. Simon Willison's [Agentic Engineering Patterns](https://simonwillison.net/guides/agentic-engineering-patterns/) inspired the rule that every bug found in testing or review gets a regression test that fails before the fix and passes after it (`AGENTS.md`). The design summary cites its papers inline. The illustrations are John Tenniel's engravings for *Alice's Adventures in Wonderland* (1865), in the public domain.
