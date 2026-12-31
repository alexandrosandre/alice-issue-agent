---
name: create-pr
description: Create a draft PR following project conventions. Use when asked to create a pull request, open a PR, or prepare a branch for review.
license: CC-BY-4.0
metadata:
  author: Alexandros Andre Chaaraoui
  source: https://github.com/alexandrosandre/alice-issue-agent
---
# Create PR

## When to Use
- Use when a user asks to create a pull request.
- Use when preparing a draft PR after completing work on a branch.

If there are pending changes (not committed), commit them before proceeding.

Create a pull request by following these steps:

1. Fetch and merge origin/master so the branch is current and mergeable:
   ```bash
   git fetch --no-tags origin +refs/heads/master:refs/remotes/origin/master
   git merge refs/remotes/origin/master --no-edit
   ```
   If the merge introduces conflicts, stop and tell the user.

2. Detect GitHub issue number from branch name or chat history if applicable.

3. Write the PR title and the description, then create the PR — or, if the branch already has an open PR, update it in place. GitHub goes through `scripts/github/rest.py`, which works in cloud sessions too (they refuse GraphQL and `gh pr`). Detect which:
   ```bash
   BRANCH=$(git branch --show-current)
   EXISTING_PR=$(python3 scripts/github/rest.py pr-for-branch "$BRANCH")
   ```
   It prints only an open PR's number, never a closed or merged one's.
   - When writing PR descriptions, PR comments, or issue comments, do not assume the reader shares the context of the chat session. Lead with what was proven or decided, keep only the details useful to a reviewer coming in cold, and strip session-internal debugging ephemera.
   - The description has two readers. A teammate who did not write the change, may not have filed the issue, and does not read code decides whether the team still wants it, whether its risks are acceptable, and what has to happen after merging. The AI code reviewers judge correctness and need the implementation, the files and the evidence. Write for both, in that order, so the teammate never digs through the reviewers' material: compared blind, descriptions with this content won for both readers over sections that opened on implementation. Before publishing, reread the opening as that teammate: every label answered, no two lines contradicting each other, no term they would have to look up.
   - Write every section from the facts at the head commit every time, never by patching an earlier version's sentences: a fact from an earlier commit is re-checked or stated as of the commit it ran on. When updating a PR, its earlier decisions and How's design choices, rejected approaches included, still hold unless the new diff changes them: carry them over and revise what it changed, since a new session may have no other record of them. So do the ticks a person made in the Before merge, After merge and Not checked lists, on each item whose text is unchanged, so the next reader still sees what was done. Refer to people as they/them. Never address the description to anyone or suggest whom to involve: whom to notify is the author's call, and they add the `@handle`s themselves.
   - **Opening** (visible, in words a product person knows: no file, function, setting, environment variable, internal term, process detail or design-doc id; teammates know Alice, previews, releases and the product's own vocabulary). After the issue references and header lines below, four GitHub alert boxes in this order, since a reader often stops at the first screen, then three checklists; the boxes other than Your decisions stay within about 200 words together, each piece said once, in the place a reader looks for it. When something must happen before the merge, a **Before merge** checklist goes right under the header lines instead, above the boxes, so a reader who stops early still sees it. The lists are GitHub task lists, never emoji, so a person can tick an item on the PR page once it is done:
     ```markdown
     > [!NOTE]
     > **What changes.** One or two sentences: what is different after merging and for whom, as they would notice it; say plainly when nothing changes for customers.
     >
     > **How it works.** One or two sentences on the approach, at the level of parts a teammate knows (which service or step changes and what it now does).

     > [!TIP]
     > **Why.** The problem in one sentence, as people experienced it, without the issue's evidence (the issue holds the problem, the PR the solution); what the change gains, with a number when you have one; then, only when checking found something the issue does not say (the real cause, a wider scope, a part of its proposal rejected and why), that finding.

     > [!IMPORTANT]
     > **Your decisions**
     > 1. **<The decision, in a few words>**
     >    - <option>: what it changes for the people affected *(recommended: why; this PR)*
     >      <one sentence of the evidence behind the recommendation, when there is some>
     >    - <option>: what it changes

     > [!WARNING]
     > **Side effects**
     > - <most serious first>

     **After merge**
     - [ ] <a step someone takes after merging>

     **Checked**
     - [x] <what was verified for real, and where>

     **Not checked**
     - [ ] <what was not verified>
     ```
     - **Your decisions** holds every decision only a person can make (whether the change is wanted, a trade-off between product outcomes, a risk to accept), and up to three choices made without them that change what users or teammates get, numbered, with one bullet per option, the recommended one marked and the one this PR builds marked *(this PR)*; "Nothing beyond approving." when there is none. Further choices made without them go in How's design choices, and so does a decision a person already made (the user in the session, or a reviewer), stated as decided, never offered again as a choice. An implementation choice goes in How's design choices, where the code reviewers read it; a code check you could run (does this line throw) is settled, fixed, or stated as not checked, never asked.
     - **Side effects**: what else changes, what could break, what cannot be undone, who else is affected, and what ships with the change (a release carrying other unreleased changes, a deploy, alarms); "None." when there are none. How the review went (findings left at a round limit, bots' opinions) is not a side effect.
     - **Before merge** names the steps a person performs before merging, without which the merge breaks something: a schema migration, which runs before the merge (`AGENTS.md`, Migrations & Compatibility), the order to merge in when another open PR changes the same files; it is left out when there is none. A risk that only needs accepting is a side effect, and review findings left open are for the author and the code reviewers, in the collapsed block, unless one changes what users or teammates get, which makes it a decision. On Alice's PRs each unticked item of the Risk section's "Before merging" list goes to its one home: a decision to Your decisions, something not verified to Not checked, a step for a person to Before merge. **After merge** names every step someone must take after merging: deploy steps, a check after the release, an issue to file for a part left open; "Nothing." only when there is truly none. Alice's own check after release is named without its wait, which the Risk section holds and a person edits there.
   - Steps a person runs keep their own visible sections after it: the schema migration and `Deploy steps` (below), then `## How to revert` only when reverting the squash commit is not enough: the steps a revert also takes (republishing a CDN copy, cleaning up written data) and the values users saved through the change that it leaves in place, so whoever reverts in a hurry finds them without opening the reviewers' block; with no such section, a plain revert restores everything. What no revert can undo (a sent email, a released client library) is said once, under Side effects. On Alice's PRs, `$RISK_DIR/screenshots.md` also keeps its own visible section when it holds screenshots (alice-assess-risk, Output), since reviewers see screenshots without clicking.
   - Everything else goes in one collapsed block, `<details><summary>For code reviewers: implementation, verification and risk</summary>` … `</details>`, with a blank line after the summary and before the closing tag so its Markdown renders: `## How` (the implementation by file and role, invariants it relies on, generated or released artifacts, then under `**Design choices**` the choices and rejected alternatives with why), `## Verification` (each check with command, environment, commit and result; what was not verified and why), the Risk section when there is one, and `## Out of scope` (problems already on master, with `path:line`). The opening summarizes and the block details, without repeating each other's sentences.
   - **Risk** exists when /ship-it left `risk-section.md` in `RISK_DIR`, as alice-assess-risk resolves it; it replaces `## Verification`, which it holds. Insert each file's text unchanged, never retyped, and check the body with `python3 scripts/alice/risk_level.py check-body <body file> "$RISK_DIR/risk-section.md" --evidence "$RISK_DIR/evidence.json"` (without `--evidence` while there is none), which renders the screenshots itself; it fails on a missing, retyped or empty part (retyping breaks screenshot embeds). When updating a PR whose body has a Risk section and there is no `risk-section.md`, carry over its Risk and Screenshots sections and check the new body against them with `check-body <body file> --old-body <earlier body file>`, which cuts both from the earlier body itself (save it with `python3 scripts/github/rest.py pr-view <n> | jq -r .body`); an earlier Risk section that still embeds its screenshots stays in view, outside the block, which the check enforces. Carry the header lines over with them (the risk line, the preview, recording and screenshots lines), unless a new `level.json` or `evidence.json` replaces them. **How to revert** is yours to write from the risk review's undo answer; a Risk section with no Undo heading means a plain revert restores everything the change itself wrote, so the section is left out unless users can save new values through the change, in which case it says what of those a revert leaves in place.
   - The title names this PR's contribution relative to `origin/master`.
   - The PR title starts with project scope(s) in square brackets, followed by a space and description: `[api] <short description>`, or `[api, shared] <short description>` for multiple scopes. The scopes are the repository's top-level areas (for example `api`, `web`, `backend`, `shared`, `clients`, `devops`, `agents`); pick the dominant area, or list several when significant changes span them. Check the title against the repository's title regex before creating the PR.
   - Issue references (`Fixes #N` / `Part of #N` per the Pull Requests & Issues rules in `AGENTS.md`) go at the top of the description, one line per issue. The header lines below follow them in this order, each a paragraph of its own, so a reviewer finds them without opening the reviewers' block:
     - on an Alice PR, the risk line, when alice-assess-risk left `level.json` (that skill's Output says what it holds): its `title` in bold, then what that level means for the people affected in a few plain words ("**Risk 4 of 4 (High)**: a mistake here changes the data every customer sees");
     - `🧪 [Preview](<url>)`, when `$RISK_DIR/evidence.json` holds a preview URL;
     - `🎥 Recording: [<caption>](<url>)`, one per recording it holds, with or without a preview;
     - when it holds screenshots, the last of those lines ends with "(screenshots below)"; with neither a preview nor a recording, the line is `🖼️ Screenshots below`;
     - `👉 Use GitHub reviews to ask, comment or approve; or [ask live](<link>)`, when `$RISK_DIR/share_url` holds a link (an Alice PR).
   - Use only the changes made in this branch, ignoring changes from merges from master. You should talk about the PR diff.
   - **Schema changes**: if a table or view definition changed, include the migration statements in the PR body.
   - **Infrastructure-as-code changes**: Ask for a manual infra run only for a deployment that nothing else reaches, naming that deployment; the reader runs every step listed, so a step the pipeline already takes costs them a needless deploy. A template the deploy pipeline deploys needs no step. A template only a person deploys gets the exact ready-to-run command for each stack and environment the change targets, written after reading the script that owns it: some are unfit to rerun as they stand, so a script name alone is not a step.
   - **Deploy steps**: If the PR requires a specific deploy order (e.g., infra before code, run migrations before deploy, coordinate two services' deploys), add a "Deploy steps" section to the PR body listing the ordered steps.
   - When updating an existing PR, first fetch its current body (the `body` field of `python3 scripts/github/rest.py pr-view "$EXISTING_PR"`), then regenerate the title and every section from the current diff, the diff-derived schema-migration / infrastructure / `Deploy steps` ones included, so a changed diff never leaves stale migration or deploy text behind. Carry over a person's own prose that is none of those sections, and what the bullets above name: the earlier decisions and design choices, a person's ticks on list items whose text is unchanged, and the Risk and Screenshots sections with their header lines.
   - Write the title to `<git-dir>/pr-title.txt` and the description to `<git-dir>/pr-body.md` (`git rev-parse --absolute-git-dir`) — with a file-writing tool or a quoted (`<<'EOF'`) heredoc, both keep backticks and quotes literal. Never inline generated text into a shell string: double quotes expand backticks and `$(...)`, and single quotes break on the first apostrophe. A session isolated to a worktree cannot write the shared git directory; it writes both files to its scratchpad directory instead and sets `PR_FILE_DIR` below to that directory rather than to `--absolute-git-dir`.
   ```bash
   PR_FILE_DIR="$(git rev-parse --absolute-git-dir)"   # pr-title.txt and pr-body.md written above
   if [ -n "$EXISTING_PR" ]; then
     git push
     PR_URL=$(python3 scripts/github/rest.py pr-edit "$EXISTING_PR" \
       --title-file "$PR_FILE_DIR/pr-title.txt" --body-file "$PR_FILE_DIR/pr-body.md")
   else
     git push -u origin "$BRANCH"
     PR_URL=$(python3 scripts/github/rest.py pr-create \
       --title-file "$PR_FILE_DIR/pr-title.txt" --body-file "$PR_FILE_DIR/pr-body.md")
   fi
   ```

4. Print the GitHub link to the new PR and open it in a browser:
   ```bash
   echo "$PR_URL"
   ```
   ```bash
   PR_NUMBER=$(echo "$PR_URL" | grep -oE '/pull/[0-9]+' | grep -oE '[0-9]+')
   gh pr view "$PR_NUMBER" --web 2>&1 || echo "PR URL: $PR_URL"
   ```
   - Skip the open step on headless environments.

## Closing

- End your response with a blockquote line: **Skills used:** then each skill name in backticks (this skill: `create-pr`; include other skills if used).
- If this skill's instructions failed or needed a workaround, update this file.
