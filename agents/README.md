# Agents

Subagent definitions Alice's skills launch. Copy the files of this folder, except this one, to the folder your coding agent loads subagents from (Claude Code: `.claude/agents/` of the repository she works on).

| Subagent | What it does |
| --- | --- |
| [`alice-transcript-reader`](alice-transcript-reader.md) | Reads one part of a transcript extract, or her memory's history, and reports what its brief asks. |

## Why a subagent of its own

A transcript holds issue text, tool output and web pages, so anyone could have written part of it. A reader that holds only the Read tool can report what the text says and do nothing it asks: it cannot run a command, edit a file or post. It also keeps a long transcript out of the session that launches it, which gets the findings instead.

## How it fits

`skills/alice-learn-from-outcomes` launches one per part of each session and one for the memory's history; `skills/alice-validate-after-release` launches it when it has to recover what an earlier session decided. The extracts come from `scripts/alice/transcripts.py` and `scripts/alice/memory.py`.
