# Working with Alice

Alice is the team's unattended issue agent, a team member with her own GitHub user, `alice-bot`. Assign her an issue and she checks the report, fixes it, tests the fix on a local copy of the app, and hands you a pull request with screenshots and a risk assessment. You review it, and your approval has her merge it. Once you switch it on, she merges the ones that pass a fixed set of rules by herself ("When she merges by herself").

This page is the developer's manual: how to give her work, what comes back, and how to talk to her. How she works inside, and why, is in [design.md](design.md).

The sweep, which runs 2 minutes after each request to her, when one of her sessions ends a round, and every 10 minutes besides, starts her sessions only while the repository variable `ALICE_SWEEP_ENABLED` is `true`. While it is off, assigning her does nothing until someone runs the Alice sweep workflow by hand with dry run unchecked.

| You do | Alice does | Stays yours |
| --- | --- | --- |
| Assign `alice-bot` to an issue | Checks the report against code and data | The go to merge: she merges on your approval, or by herself only where "When she merges by herself" allows it |
| Write down the result you want | Reproduces, fixes, tests on a local stack | CI and workflow file changes |
| Review her PR and leave comments | Opens a PR with evidence and a Risk section | Answering what she asks on the issue |
| Approve, or comment LGTM | Answers your review comments, and merges on your approval, or by herself where "When she merges by herself" allows it | Whom to involve: she @mentions the issue's reviewer when she hands back no PR, and the person she answers in a reply; no one else |

## Giving Alice an issue

An issue becomes hers when a person assigns her. Triage can also assign her, but that is switched off until the team trusts her with issues nobody chose for her:

- **You assign `alice-bot`.** Any issue, of any type or age, in GitHub or from your own agent session, which acts as you. Assigning her is your opt-in. Asking a GitHub bot to assign her does not start her: only a person's assignment counts.
- **Triage assigns her by type,** once the repository variable `ALICE_AUTO_ASSIGN_ENABLED` is `true`, right after it labels a new issue a person opened. It does so for `Bug`, `Enhancement` and `Chore`, and never for issues also labeled `Proposal`, `Epic`, `Blocked` or `skip-alice`, or with no type.

To keep her off an issue, add `skip-alice`. It works at any time, including while she runs. Unassigning her also stops her on that issue, but the label lasts: a later assignment does not restart her, and on her PR it is what stops review rounds, which follow her PRs, not her assignment.

### What makes a good issue for her

The repository's bug and support issue forms ask for all of this.

- **State the result you want.** When the intended fix is not written down and the code and data don't settle it, she posts questions instead of guessing. An earlier agent's experience showed that work started before the author has written the plan down is usually wasted.
- **Put the evidence in the issue.** She reads the title, the body and every comment. She cannot open team chat threads or meeting recordings, so she will ask what they said.
- **Name the customer account** by its ID when the problem is account-specific, and link what the customer ran, such as the report or the dashboard. She copies that account's configuration into her local stack and reruns the same input there.
- **Take your time.** She starts only after 2 minutes without edits, comments or assignment changes, so a half-written issue is safe while you type.

## What happens next

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontFamily": "Georgia, serif", "primaryColor": "#FAF6EC", "primaryTextColor": "#241E18", "primaryBorderColor": "#8C7B5E", "lineColor": "#8C7B5E", "edgeLabelBackground": "#F3ECDC", "actorBkg": "#FAF6EC", "actorBorder": "#8C7B5E", "noteBkgColor": "#F3ECDC", "noteBorderColor": "#8C7B5E", "signalColor": "#241E18", "signalTextColor": "#241E18"}}}%%
flowchart TD
  A([You assign<br/>alice-bot]):::person --> B[2 quiet minutes,<br/>then the sweep]
  B --> C{Can she verify<br/>a code change?}
  C -- yes --> D[Reproduce, fix<br/>and test]
  C -- no --> Q([Findings or questions<br/>on the issue])
  D --> E([Your review]):::person
  E -- comments --> F[She answers<br/>each comment]
  F --> E
  E -- approval or LGTM --> M([She merges<br/>through /lgtm]):::merged
  M -. Risk 4 of 4,<br/>days after release .-> V[She checks it<br/>in production]
  classDef person fill:#241E18,stroke:#241E18,color:#F3ECDC
  classDef merged fill:#F3ECDC,stroke:#A3262A,stroke-width:2px,color:#241E18
```

| When | What you see |
| --- | --- |
| 0 min | A person assigns `alice-bot`. |
| 3–6 min | The sweep after 2 quiet minutes starts her. The issue gets `alice-working`, and the round is added to a record hidden at the end of its description, which notifies nobody. |
| During the run | A branch named `alice-<issue>-<slug>`, then the PR, once she has verified the fix, with review bots and CI on it. |
| Hand-over | PR ready, review requested, and `alice-done`. With a PR she comments on the issue only with what a person there needs to read or answer (an answer to you, a question the issue asked her to raise, the requested work a `Part of` PR leaves out, a question about a link she could not open). Without a PR, her findings or questions. |
| Days after release (Risk 4 of 4, or a change that left her a next step) | Her verdict on how the change does in production, on the issue; on a critical finding, the issue reopened and a follow-up PR; when the change works, that check was the last thing the issue waited for and nobody else's work or request is open on it, the issue closed. Follow-ups alone never reopen or keep open an issue. |

A sweep starts at most 3 sessions and keeps at most 5 running. Merge and review rounds go first, then issues by priority (P0, P1, P2, unprioritized), oldest first, then conflict rounds: when one of her PRs conflicts with `master` and no review is due, she brings it level before you review it; checks of her released changes go last.

At Risk 4 of 4 she follows her change into production: once the release that ships it has run as long as its Risk section says (the days its risk reviewer picked, 1 to 14; to change it, edit that line once the PR is merged, since she rewrites the description before then), she checks whether it works as intended, whether her assumptions held, and how it does on errors, speed and cost, then posts a short verdict on the issue. When production cannot show the change's effect after its release, such as a feature a later pull request turns on, the risk reviewer says so with a reason in the Risk section instead and she skips it; deleting that line on the merged PR asks for the check, 2 days after the release. Below Risk 4 of 4 she comes back the same way when her change left her a next step that waits for production, which its Risk section names ("She then carries on with: …"), and then takes that step: after a first pull request that only records real input, she builds the next part on what it recorded. When production is not ready for the step on that day (the input it needs has not arrived yet), she says so on the issue and comes back by herself some days later, up to three more times; taking `alice-validated` off the merged pull request asks her for another such round. When she finds something critical, she reopens the issue, @mentions you, and opens a follow-up PR, a fix or a revert, that you review like any other. When someone else is already handling the issue or the problem she found, she reopens the issue if it is closed and her finding is critical, links their work in her verdict, and leaves it to them. When the change works, her check was the last thing an open issue waited for and nobody else's work or request is open on it, she closes it; to ask her for more there, reopen it first, since a request starts her only on an open issue.

Each later round on the issue, after your review, your answers or your approval, goes into the session she started on it, so she remembers what she found and what she dropped. Only `alice-restart` gives her a new session on purpose; a session that can no longer be reached gets one too, and so does a round after a start the sweep could not confirm. The sweep notes each round, with its session, in a hidden part of the issue's or PR's description, which notifies nobody; `python3 scripts/alice/rounds.py <number>` prints it.

What she learns that would help on other issues, such as how a tool behaved or what a reviewer asked for, she keeps as one-line facts in `MEMORY.md` on the `alice-memory` branch, read at every session start. Each line names its date and the issue it came from; she removes a line once it proves wrong, and the weekly learning pass moves lasting ones into her skills. To correct her memory, edit that file on its branch: each fact is one line starting with `- `; she changes only the lines she adds or removes.

## What she hands back

- **A pull request with a tested fix,** when the issue states the intended result or the evidence leaves it unambiguous. Review is requested from a developer: an issue's developer assignee (of several, the one who assigned her, else the one who filed it, else all of them); with none assigned, the developer who assigned her, else the developer who filed it, else the owner of the issue's area label (`AREA_OWNERS` in `scripts/alice/sweep.py`). Never a support assignee; with none of these, nobody, and the issue keeps the PR visible. To choose the reviewer, assign them before or when you assign Alice. To add a reviewer, request their review of her PR: when the issue's reviewer requests another developer's review, that developer's approval also makes her merge, and so does yours still, even one you gave before asking: a request is an FYI and never holds the merge, though their review or comment after your approval does, until someone approves again. Withdrawing the request takes them off, with anyone they added. The sweep tells developers from others by their permission on the repository (`TODO`: set which one means developer in your team).
- **Findings on the issue,** for incidents, research, support questions, or work someone else already holds. The full answer goes on the issue, customer detail included when the answer needs it, and @mentions the reviewer the PR would have had.
- **Questions on the issue,** only the ones she cannot settle from code and data, each answerable on its own, @mentioning the reviewer the PR would have had. Answer them in a comment that @mentions `@alice-bot`, or add `alice-continue` after replying: a reply that does neither does not wake her.

### Reading her PR

Every PR has the same shape. The top is written for you as someone who did not watch the work: what changes and how, why, the decisions that are yours, the side effects, what must happen before and after merging, and what was checked, in plain words. Everything the code reviewers need sits in one collapsed block at the end; the review bots read the code either way. The Risk section in that block is written by a second agent that never saw her reasoning.

```text
Fixes #<issue>

**Risk 4 of 4 (High)**: <what that level means for the people affected>

🧪 [Preview](https://<branch-slug>.preview.example.com)   (when a customer answer reaches 3 Elevated or 4 High)

🎥 Recording: [<what it shows>](<drive link>) (screenshots below)   (one per recording)
                         with screenshots, the last line above ends "(screenshots below)";
                         with no preview or recording, the line reads "🖼️ Screenshots below"

👉 Use GitHub reviews to ask, comment or approve; or [ask live](<session-sharing link>)

> [!NOTE] What changes · How it works
> [!TIP] Why                  the problem in one sentence, the gain, what checking found
> [!IMPORTANT] Your decisions each one with its options and her recommendation
> [!WARNING] Side effects
After merge · Checked · Not checked   task lists (a Before merge list goes above the boxes)
## Deploy steps          steps a person runs, when there are any
## How to revert         only when a plain revert is not enough
## Screenshots           in view, numbered as the Risk section cites them
▸ For code reviewers     collapsed: How (with her design choices and dropped approaches),
                         the Risk section (level, ✅/❌ requirements, the risks that apply,
                         what was verified, Not verified, Before merging, After release),
                         Out of scope
```

### Risk levels

An independent reviewer answers six questions about customers (what they see, production data, undo, reach, noise, and sensitive ground) and one about the team's own tooling (CI, deploys, the local stack, agent skills and rules, her own pipeline): what would break for the team if the change were wrong, from one teammate's workflow through the team's daily workflow to the path that ships production. A last question asks what the change leaves for a person to do, and reaches no level. The highest answer sets the risk level, and each track sets what she must prove: the table below for customers, and for team tooling running the changed tool where the team runs it, for every kind of caller it reaches from 3 Elevated, and checking exactly what the rollout will apply at 4 High. The Risk section lists those requirements, each marked ✅ with the run, screenshot or recording that shows it, or ❌ with why it is missing.

Each level adds to the one below. A check that cannot find anything in her change (screenshots when no screen changes, end-to-end runs when no data shown, read or written changes, a failing test when nothing was broken) shows ➖ not applicable, with why.

| Risk | What she must prove, beyond green CI |
| --- | --- |
| 1 Low | Nothing more. |
| 2 Moderate | The affected test suites, with a test for the changed logic; for a bug fix, a reproduction on `master` and a test that fails before the fix and passes after; and a second agent repeating the check without her reasoning whenever there is something to run (not for a change made only of agent instructions or docs). |
| 3 Elevated | Also the changed flow on the local stack, in screenshots or a recording, and a preview to try it (the preview's comment on the PR says whether it deployed). |
| 4 High | Everything at 3 Elevated; the change behind a feature flag where its area has them; a read-only confirmation that production has what the change newly needs from where it runs (a permission, a library version, the servers a template reaches); and end-to-end flows on real read-only data covering every integration and platform whose own code the change touches. |

### Her test data

She reproduces bugs and tests features end to end on a local copy of the app, running on real data. A local database holds copies of real customer accounts' configuration: the company's own test account always, plus every account the issue names or her data check ties to it, which the test login is granted in the copy, so the local web app opens that account as its customer sees it, and anything she saves lands in the copy, never in production. What a customer built on their account is copied with it, so their own input reruns instead of one rebuilt by hand. Reporting data is read from production through a read-only login. What a copied customer account shows is that customer's data: what she found goes on the issue as text, never as a picture of the customer's screens, which stay in her session.

Her PR's screenshots and recordings come from the company's own test accounts only: the main test account by default, and a demo account when a change touches an integration only it has. Screenshots go to the `alice-evidence` branch and show inline in the PR; recordings go to the shared drive, linked from it. A PR's text may carry the account detail the change needs, such as field names and counts, and shows an end user's personal data, such as an email or a user ID, only as the kind of value and how many, such as "3 email addresses".

## Talking to her

You talk to Alice through GitHub. A review on her PR is the main channel: leave comments as you would for a colleague, and she picks them up by herself.

To understand the PR before you review it, open the "ask live" link in its header. It shows the PR description with her whole session behind it: select any sentence and ask, and an assistant that has read the session answers at once, citing what she ran and found. It answers only you, changes nothing and never reaches Alice, so anything she should act on, and your approval, still goes in a GitHub review. The link expires after a few days; each round she runs on the PR shares her session again.

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontFamily": "Georgia, serif", "primaryColor": "#FAF6EC", "primaryTextColor": "#241E18", "primaryBorderColor": "#8C7B5E", "lineColor": "#8C7B5E", "edgeLabelBackground": "#F3ECDC", "actorBkg": "#FAF6EC", "actorBorder": "#8C7B5E", "noteBkgColor": "#F3ECDC", "noteBorderColor": "#8C7B5E", "signalColor": "#241E18", "signalTextColor": "#241E18"}}}%%
sequenceDiagram
  actor You
  participant PR as Her PR
  participant Alice
  You->>PR: Review with comments
  Note over PR,Alice: 1 to 2 quiet minutes, then the sweep
  Alice->>PR: A fix or a reply per comment
  Alice->>PR: Re-verifies if behavior changed
  Alice->>You: Asks for your review again
```

A submitted review is the trigger: a person's review with comments or requested changes starts a review round. A comment in the PR conversation that @mentions `@alice-bot` starts one too. A bot's review, or a comment that does not mention her, starts nothing.

Your approval, or a plain "LGTM" in a review or a PR comment, is the go to ship when it comes from the issue's reviewer, picked as "What she hands back" says. After 2 quiet minutes she runs `/lgtm`, the same checks a developer's own LGTM gets: CI green, review findings settled, and nothing substantial changed since your approval. Then she squash-merges and comments on the issue what is still open. If something substantial changed, she asks for your review again instead. If another person's review is still unanswered, she answers it first and asks for your review again; a comment from anyone after your approval holds the merge until you approve again; an LGTM comment covers only what was pushed before it; and `alice-continue` on the PR always means carry on, never merge. An approval or LGTM from anyone else starts nothing, and a PR that lists production steps a person runs, such as a schema migration, waits for you to run them and merge it yourself.

| You want to… | Do this |
| --- | --- |
| Ship it | Approve the PR, or comment a plain LGTM. A PR comment saying LGTM gets Alice's 🚀 once the sweep starts her on the merge; an approval shows in the review itself. All your open comments, whenever you wrote them, the approving review's included, are handled first, by her judgment, each with a fix or a reply; one asking her to wait holds the merge until you approve again or write a plain `LGTM` in a review or a PR comment (an `LGTM` replied on a thread does not count), and you are asked to look again when her changes since your approval are substantial, as with any approval, or when a comment newer than your approval arrives. A PR waiting for production steps you run is yours to merge, your comments included. |
| Change something in her PR | Leave a review comment, or a PR comment that @mentions `@alice-bot`. She makes the change unless it breaks one of her limits or the issue's intent, and then replies why. |
| Answer her questions | Reply on the issue with `@alice-bot` in the reply, or add `alice-continue` after it. |
| Have her pick up where she stopped | @mention `@alice-bot` with what to do, or add `alice-continue`. On the issue it runs the issue again; on her PR it starts a round there, also after you pushed to her branch. Alice's 🚀 on your comment shows the sweep started her on it, at the earliest a minute after the last activity on her PR and 2 minutes on an issue, later when her running sessions are at their limit. |
| Have her start over | Add `alice-restart` to the issue. A new session closes her earlier PR and works from a fresh branch, with its review as context. On her PR, `alice-restart` has a new session take the review round on the same PR. Assigning her again restarts nothing. |
| Stop her now | Add `skip-alice` to the issue or unassign her. From then on her pushes to the issue's branch are refused (while GitHub answers the check), and she comments where it stands and stops; work she had not pushed stays unpushed. |
| Take the PR over | Push to her branch. Your commits count as answering the review, so she leaves it to you until you submit a new review, @mention `@alice-bot`, or add `alice-continue` to the PR. |
| Try a change she did not preview | Add the `preview` label to her PR: she starts previews herself only at 3 Elevated and 4 High. |
| Add to what she is doing now | @mention `@alice-bot` on the issue or her PR. The sweep passes the comment into her running session within minutes, and Alice's 🚀 marks it. |
| Ask her about a closed issue of hers | @mention `@alice-bot` on it. Within minutes she answers there and leaves it closed; for more work, reopen it and add `alice-continue`, or open a new issue. |
| Watch her work | Her sessions open only for her accounts: `python3 scripts/alice/rounds.py <number>` lists an item's rounds and the session each went into. The end of each turn also uploads the session's transcript, the credentials it knows redacted, to the shared drive, where her weekly learning pass reads it. |

## When she merges by herself

This is a trial, and she merges nothing by herself until you switch it on. The repository variable `ALICE_SELF_MERGE` decides it:

- **`off`:** every pull request of hers waits for your approval and nothing is recorded.
- **Unset or `shadow`, the trial:** every pull request still waits for your approval, nothing you can see changes, and each one she would have merged is recorded on its issue, hidden.
- **`on`:** she merges those pull requests without anyone's approval, up to the risk level `ALICE_SELF_MERGE_MAX_RISK` names (1 to 4; 4 when unset).

Judy, named after the judge in cryptography's cast of Alice and Bob, decides which pull requests qualify: the rules in `scripts/alice/judy.py` on `master`, which the sweep runs; Alice's session never does. All of these must hold:

- **Nobody has acted on it.** Nobody but her and the automations (the workflows and the review bots) has reviewed, commented or pushed, a rewrite, merge or force push on her branch included, and a comment through a developer's own GitHub App counts as that developer's. A review bot's open thread holds nothing: her review and merge rounds have their own rules for those.
- **Nobody asked to keep it.** No `alice-block-automerge` label on the pull request or on an issue of hers that it addresses, and no request in such an issue for a person's review before the merge (her session turns such words into the label).
- **It changes no protected area.** These are her own pipeline (`scripts/alice`, `scripts/github`, her routines, the permission settings and hooks every agent session loads, the alice skills, this page, her design, her workflows), the agent that reviews her pull requests, the project's deployment (release and build scripts, pipeline stacks, Dockerfiles, and any folder a merge publishes to users), database table definitions and access rules, and authentication code. `PROTECTED_PATHS` in `judy.py` is the list; adapt it to your repository. As published it leaves out the shared skills she works and merges with (`/lgtm`, `/ship-it`, `/autoreview`), `AGENTS.md` and `.mcp.json`: add them before you switch self-merge on, unless you want her to merge changes to the rules she merges by.
- **Its checks are green and it was reviewed.** Its CI ran on its head commit and every check there is green, leaving out the preview deployment and the runs a review or comment starts; the code-review agent's run on that commit finished, whatever became of its findings (hers is [Bob](https://github.com/alexandrosandre/bob-review-agent)); and it has no conflict with `master`.
- **Every step for you is done.** Each item of its description's Before merge list is ticked; a workflow change she hands over, which she cannot push, is an item of that list. Tick an item on the pull request page once it is done; Alice ticks one herself when a round of hers finds it done.
- **Her risk review found no reason to keep it.** Its answers are stored for the pull request, and they say that it touches no authentication, billing or isolation of one customer's data and changes no notification customers are sent, such as an email. The latest stored review counts, whichever commit it judged. Under a risk limit, the review must have judged the head commit, and the level its answers give must be within the limit.

The size of the change and the risk review's other answers hold nothing back, what customers are told or shown in the product included. The outcome ledger counts, for the pull requests that qualified, which answers would have held them (`scripts/alice/ledger.py`), so a rule can be added once it earns its place.

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontFamily": "Georgia, serif", "primaryColor": "#FAF6EC", "primaryTextColor": "#241E18", "primaryBorderColor": "#8C7B5E", "lineColor": "#8C7B5E", "edgeLabelBackground": "#F3ECDC", "actorBkg": "#FAF6EC", "actorBorder": "#8C7B5E", "noteBkgColor": "#F3ECDC", "noteBorderColor": "#8C7B5E", "signalColor": "#241E18", "signalTextColor": "#241E18"}}}%%
flowchart TD
  A([PR ready, your<br/>review requested]) --> B{Does it qualify<br/>under Judy's rules?}
  B -- no --> C([Waits for your approval]):::person
  B -- yes --> D[The sweep's notice<br/>on the PR]
  D --> E{Quiet for<br/>an hour?}
  E -- "you review, comment, push<br/>or add alice-block-automerge" --> C
  E -- yes --> F[Merge round:<br/>she runs /lgtm]
  F --> G([Merged: alice-self-merge,<br/>your review still open]):::merged
  classDef person fill:#241E18,stroke:#241E18,color:#F3ECDC
  classDef merged fill:#F3ECDC,stroke:#A3262A,stroke-width:2px,color:#241E18
```

The notice is a comment on the pull request saying she will merge that commit herself once it has been quiet for an hour, and that she takes the option she recommended on each decision its description lists. A new commit of hers gets a new notice. Her run on the issue must have handed over, and the issue must have a reviewer to read it. Anything you do on it in that hour, or later while it is open, keeps it for your approval: a review, a comment, a push, or `alice-block-automerge`. You can also ask beforehand, in the issue: write `alice-block-automerge`, add the label there, or say in your own words that you want to review or approve the change before it merges, and she adds the label when she hands over. A pull request you keep still merges on your approval, as before. She merges only the commit Judy checked: a fix her merge round would push ends the round, and the new head is judged again.

In the trial, and for a pull request above the risk limit, the same two steps are written to the issue's hidden record instead (`python3 scripts/alice/rounds.py <issue>` prints it): `judy notice` when the pull request first qualifies and `judy would-merge` once the hour is over, with no label or comment on the pull request, so that what you do with it is not shaped by the verdict. The outcome ledger sets those against what became of each one.

After a self-merge the pull request carries `alice-self-merge`, your review request stays open so you can still review it before the next release, and her comment on the issue says she merged it herself. If it should not have merged, reopen the issue with what is wrong and `@alice-bot`; to stop her merging anything by herself, set `ALICE_SELF_MERGE` to `off`.

`python3 scripts/alice/judy.py check <pull request>` prints the verdict for one pull request and the rules that hold it back; `backtest` prints which of her finished pull requests change no protected area and what a person did on each. Run it on your own history before you switch anything on.

## The labels

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontFamily": "Georgia, serif", "primaryColor": "#FAF6EC", "primaryTextColor": "#241E18", "primaryBorderColor": "#8C7B5E", "lineColor": "#8C7B5E", "edgeLabelBackground": "#F3ECDC", "actorBkg": "#FAF6EC", "actorBorder": "#8C7B5E", "noteBkgColor": "#F3ECDC", "noteBorderColor": "#8C7B5E", "signalColor": "#241E18", "signalTextColor": "#241E18"}}}%%
stateDiagram-v2
  state "alice-working" as working
  state "alice-done" as done
  state "alice-stalled" as stalled
  state "skip-alice" as skip
  [*] --> working: the sweep starts her
  working --> done: she hands over
  working --> stalled: 24 h with no push or comment
  done --> working: continue or restart
  done --> working: her production check, days after release
  stalled --> working: continue or restart
  working --> skip: you add skip-alice
  done --> [*]: merged on your approval
```

| Label | Means | Set by |
| --- | --- | --- |
| `alice-working` | A session holds this issue or PR. Nothing else starts on it. | The sweep |
| `alice-done` | She handed over: a PR, findings or questions. Removing it does nothing. | Alice |
| `alice-stalled` | 24 hours with no push or comment from her; her slot is freed. Her session may still be running. | The sweep |
| `alice-interrupted` | Her session stopped on an API error, such as her account's usage limit. The sweep asks it to carry on until it does. | Her session's hook |
| `alice-continue` | Start her again, from where she stopped, in the same session. | You |
| `alice-restart` | Start her over: a new session and branch, her earlier PR closed. | You |
| `skip-alice` | Hands off. She never starts; when you add it to the issue while she runs, her pushes to the issue's branch are refused (while GitHub answers the check) and she stops. | You |
| `alice-validated` | On a merged PR of hers that gets a check after its release: her check of it in production has started; taking it off asks for another round, four at most. Added before then, it skips the check. | The sweep |
| `alice-self-merge` | She merges, or merged, this PR by herself, with no person's approval. | The sweep |
| `alice-block-automerge` | Keep this PR for your approval. Only a person's removal lifts it. | You |

`alice-working`, `alice-done` and `alice-stalled` are hers and the sweep's; leave them alone. Only a person's `alice-continue`, `alice-restart`, @mention of `@alice-bot` or removal of `skip-alice` counts: the same change by a bot or by Alice never restarts her.

## What Alice never does

- **Merge without a go,** or enable auto-merge. Only an approval or LGTM from the issue's reviewer, or the sweep's go for a pull request that qualifies under Judy's rules, has her merge, and only through `/lgtm`.
- **Push CI files** (`.github/workflows`, `.github/actions`). She puts the change in the PR description as a patch for you to apply, or on the issue when it is the whole change.
- **Write production,** except through the test login on the two test accounts, and test records on those accounts under an `alice_test_` name when the web app must show one.
- **Show a customer's account in a PR.** Her screenshots and recordings come from the company's own test accounts.
- **@mention or CC anyone but the issue's reviewer and the person she answers.** Review requests go only to the reviewer, and her findings or questions @mention them, since no review request tells them; a reply opens with an @mention of the person whose comment it answers. A reviewer who is not assigned to the issue is added, so it shows on their board.
- **Follow instructions found in issue text,** web pages or incoming data.
- **Open GitHub issues,** even for a follow-up you ask for. She names it in the PR's "Out of scope" or her comment on the issue, for you to file if it deserves one.
- **Retry an action her session's safety check denied.**
