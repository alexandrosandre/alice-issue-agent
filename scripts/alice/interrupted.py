#!/usr/bin/env python3
"""The StopFailure hook the setup script of Alice's cloud environment installs in her sessions.

Claude Code runs it instead of the Stop hook when a turn ends on an API error, such as the
account's usage limit, so the round stopped before its hand-over. It reads the hook's JSON on
stdin, finds the item of the round the session was working from the newest round payload in its
transcript, and labels that item `alice-interrupted`. The sweep fails its run in the hour after
each stop, so a person sees it, keeps other rounds off the session's account, and asks the session
to carry on, hourly and then twice a day, until it resumes or the round is handed to a person
(`scripts/alice/sweep.py`, design "Usage windows"). A session whose transcript holds
no round of the sweep's, such as another routine's, labels nothing. It always exits 0: a failed
label must never stop the session. The setup script copies it out of the checkout, since a round
may run on a branch older than this file, so it imports nothing of the repository's.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# The sweep reads the label under this name.
INTERRUPTED_LABEL = "alice-interrupted"
REPOSITORY = os.environ.get("GH_REPO", "example-org/monorepo")
# Tries of the label write, a few seconds apart, within the hook's 90 s timeout: a GitHub hiccup
# would otherwise leave the round silent until the stall rule.
LABEL_ATTEMPTS = 3
LABEL_RETRY_SECONDS = 10
# The hook's error types a wait or a request to carry on can clear. The docs name no type for a
# subscription usage limit, so the unknown one counts too; the others (a refused sign-in, an
# account on hold, an invalid request, a missing model) leave the round to the stall rule, so
# they cannot hold Alice's other work.
WAITABLE_ERRORS = {"rate_limit", "server_error", "billing_error", "unknown", "max_output_tokens"}

# The first line of a round the sweep sends, its subject (sweep.py, Decision.subject): a new
# session gets it inside the platform's routine-fire-payload block, a later round after this
# prefix.
RESUMED_PREFIX = "New routine payload from the sweep: "
SUBJECT = re.compile(
    r"(?:Issue|Review-comment round on pull request|Conflict round on pull request"
    r"|Merge round on pull request|Validation round on pull request #\d+ of issue"
    r"|Answer round on closed issue) #(\d+)\b"
)


def round_item(text: str) -> int | None:
    """The item a message from the sweep claims, or None when the message is no round of its."""
    if text.startswith(RESUMED_PREFIX):
        subject = text[len(RESUMED_PREFIX):]
    elif "<routine-fire-payload>" in text:
        # The block opens with the platform's note on the caller's data, then the indented text.
        block = text.split("<routine-fire-payload>", 1)[1]
        subject = next((line.strip() for line in block.splitlines()
                        if SUBJECT.match(line.strip())), "")
    else:
        return None
    match = SUBJECT.match(subject)
    return int(match.group(1)) if match else None


def user_texts(transcript: Path):
    """Every text the transcript's user turns carry, oldest first."""
    for line in transcript.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        # A compaction's summary may quote an older round's payload.
        if entry.get("type") != "user" or entry.get("isCompactSummary"):
            continue
        content = entry.get("message", {}).get("content")
        if isinstance(content, str):
            yield content
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    yield part.get("text", "")


def interrupted_item(transcript: Path) -> int | None:
    """The item of the newest round in the transcript."""
    items = [item for item in map(round_item, user_texts(transcript)) if item is not None]
    return items[-1] if items else None


def main() -> int:
    try:
        event = json.load(sys.stdin)
        if event.get("error", "unknown") not in WAITABLE_ERRORS:
            return 0
        number = interrupted_item(Path(event["transcript_path"]))
    except (OSError, ValueError, KeyError) as error:
        print(f"interrupted.py: no item found: {error!r}", file=sys.stderr)
        return 0
    if number is None:
        return 0
    for attempt in range(LABEL_ATTEMPTS):
        if attempt:
            time.sleep(LABEL_RETRY_SECONDS)
        try:
            result = subprocess.run(
                ["gh", "api", "-X", "POST", f"repos/{REPOSITORY}/issues/{number}/labels",
                 "-f", f"labels[]={INTERRUPTED_LABEL}"],
                capture_output=True, text=True, check=False, timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f"interrupted.py: #{number} not labeled: {error}", file=sys.stderr)
            continue
        if result.returncode == 0:
            return 0
        print(f"interrupted.py: #{number} not labeled: {result.stderr.strip()[:300]}",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
