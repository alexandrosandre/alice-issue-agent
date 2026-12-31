"""GitHub text as a person sees it: what an agent reads of an issue, a pull request, a review or a
comment, without what GitHub never shows (HTML comments, invisible format characters), where
instructions could hide, in the shape its Markdown had (HtmlText). Used by
scripts/alice/issue_text.py and `scripts/github/rest.py --visible`; its gh() runs every GitHub call
of rest.py and of the scripts that import it.

The text comes from GitHub's own HTML rendering (`body_html`), which leaves hidden comments out
wherever Markdown puts them, with each link's address after its text and the format characters
removed; callers report how many were left out and where, without quoting them.
"""
import html.parser
import json
import re
import subprocess
import unicodedata

# A cloud session's proxy can leave a read hanging (scripts/alice/wait_preview.py).
GH_TIMEOUT_SECONDS = 120
# Asks the REST API for each body as written and as GitHub renders it.
FULL_BODIES = "Accept: application/vnd.github.full+json"
# Every workflow posts as this bot, so only the exact tags below are exempt in its comments: any
# other HTML comment in them, a look-alike included, is reported.
WORKFLOW_ACTOR = "github-actions[bot]"
# The tags your workflows open their upserted comment with, to find it again on a re-run, such as
# the preview deployment's (scripts/alice/wait_preview.py). TODO: list yours.
WORKFLOW_TAGS = ("<!-- preview-deployment -->",)
BLOCK_TAGS = {"p", "div", "br", "li", "tr", "pre", "blockquote", "hr", "table", "details",
              "summary", "h1", "h2", "h3", "h4", "h5", "h6"}


class GhError(Exception):
    """A gh call that failed or hung, with gh's own message."""


class HtmlText(html.parser.HTMLParser):
    """The text of GitHub's rendered HTML in the shape its Markdown had: code fenced and kept
    verbatim, quotes marked `>` and struck text `~~`, list items numbered or bulleted and
    indented by depth, a suggested change's rows marked `-` (removed) and `+` (added), and each
    link's address after its text, since the address is often what an issue points at (a site, a
    recording, a thread), inline code marked with backticks. A quoted, struck or code "LGTM"
    therefore never reads as a plain one."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.open_links: list[tuple[str, int]] = []
        # One entry per open list: the next item's number, or None for a bulleted list.
        self.lists: list[int | None] = []
        # Where each open <pre> starts in `parts`, to fence it once its content is known.
        self.open_pres: list[int] = []
        # Where each open inline <code> starts in `parts`, to delimit it once its content is known.
        self.open_codes: list[int] = []
        # Where each open <blockquote> starts in `parts`, to mark its lines once it closes.
        self.open_quotes: list[int] = []
        # A list marker was just written, so the item's first block stays on its line.
        self.after_marker = False
        # Format characters removed as they arrived, so none shapes the layout.
        self.hidden = 0

    def visible(self, value: str | None) -> str:
        """`value` without format characters, counting them in `hidden`."""
        kept = "".join(c for c in value or "" if unicodedata.category(c) != "Cf")
        self.hidden += len(value or "") - len(kept)
        return kept

    def append_content(self, text: str):
        """Writes text that is the item's content, so a later block starts a new line."""
        self.parts.append(text)
        self.after_marker = False

    def line_break(self):
        """Ends the line, leaving at most one blank line between blocks."""
        if self.after_marker:
            return
        tail = "".join(self.parts[-3:])
        if len(tail) - len(tail.rstrip("\n")) < 2:
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        attributes = {name: self.visible(value) for name, value in attrs}
        classes = attributes.get("class") or ""
        if tag in ("ol", "ul"):
            # A list opening an item with no text before it starts on its own line.
            self.after_marker = False
        if tag in BLOCK_TAGS:
            self.line_break()
        if tag == "pre":
            self.open_pres.append(len(self.parts))
        if tag == "blockquote":
            self.open_quotes.append(len(self.parts))
        if tag in ("del", "s", "strike") and not self.open_pres:
            self.append_content("~~")
        if tag == "code" and not self.open_pres:
            self.open_codes.append(len(self.parts))
        if tag == "ol":
            # As a browser reads it: leading ASCII digits; anything else numbers from 1.
            start = re.match(r"\s*([+-]?[0-9]{1,9})", attributes.get("start") or "")
            self.lists.append(int(start.group(1)) if start else 1)
        if tag == "ul":
            self.lists.append(None)
        if tag == "li":
            number = self.lists[-1] if self.lists else None
            indent = "   " * max(0, len(self.lists) - 1)
            if number is None:
                self.parts.append(f"{indent}- ")
            else:
                self.parts.append(f"{indent}{number}. ")
                self.lists[-1] = number + 1
            self.after_marker = True
        if tag == "td" and "blob-code-deletion" in classes:
            self.parts.append("- ")
        if tag == "td" and "blob-code-addition" in classes:
            self.parts.append("+ ")
        if tag == "a":
            # A mention's address is only its profile, and would split "@alice-bot LGTM" apart;
            # an address inside code would change the code.
            href = "" if "user-mention" in classes or self.open_pres else attributes.get("href")
            self.open_links.append((href or "", len(self.parts)))
        if tag == "img":
            self.append_content(f"[image {attributes.get('alt') or ''}: {attributes.get('src')}]")
        if tag == "input" and attributes.get("type") == "checkbox":
            self.append_content("[x]" if "checked" in attributes else "[ ]")

    def handle_endtag(self, tag):
        if tag == "a" and self.open_links:
            href, start = self.open_links.pop()
            if href and href != "".join(self.parts[start:]).strip():
                self.append_content(f" ({href})")
        if tag == "pre" and self.open_pres:
            start = self.open_pres.pop()
            code = "".join(self.parts[start:])
            # Longer than any backtick run inside, so code holding a fence cannot close it.
            longest = max((len(run) for run in re.findall("`+", code)), default=0)
            fence = "`" * max(3, longest + 1)
            self.parts[start:] = [fence, "\n", code if code.endswith("\n") else code + "\n",
                                  fence]
            self.after_marker = False
        if tag == "blockquote" and self.open_quotes:
            start = self.open_quotes.pop()
            quoted = "".join(self.parts[start:]).strip("\n").split("\n")
            self.parts[start:] = ["\n".join(f"> {line}" if line else ">" for line in quoted),
                                  "\n"]
        if tag in ("del", "s", "strike") and not self.open_pres:
            self.parts.append("~~")
        if tag == "code" and not self.open_pres and self.open_codes:
            start = self.open_codes.pop()
            code = "".join(self.parts[start:])
            # Longer than any backtick run inside, padded where the code starts or ends with one.
            longest = max((len(run) for run in re.findall("`+", code)), default=0)
            delimiter = "`" * (longest + 1)
            padding = " " if code.startswith("`") or code.endswith("`") else ""
            self.parts[start:] = [delimiter, padding, code, padding, delimiter]
            self.after_marker = False
        if tag == "li":
            # An item with no text (an image, a checkbox) still ends its line.
            self.after_marker = False
        if tag in ("ol", "ul") and self.lists:
            self.lists.pop()
        if tag in ("td", "th"):
            self.parts.append(" | ")
        if tag in BLOCK_TAGS:
            self.line_break()

    def handle_data(self, data):
        data = self.visible(data)
        if not self.open_pres:
            # GitHub's HTML puts line breaks between tags; outside code they are layout, not
            # text, and would split a table row over lines or add blank lines after a block.
            if not data.strip() and "\n" in data:
                return
            if "".join(self.parts[-1:]).endswith("\n"):
                data = data.lstrip("\n")
        if data:
            self.append_content(data)

    def text(self) -> str:
        return "".join(self.parts).strip()


def visible_text(raw: str, rendered: str) -> tuple[str, int, int]:
    """The text of GitHub's rendering without format characters, the hidden comments the source
    had, and how many format characters were removed."""
    parser = HtmlText()
    # GitHub sends null for an empty body.
    parser.feed(rendered or "")
    parser.close()
    text = parser.text()
    # A `<!--` the rendering still shows is visible text, such as one inside code; the source
    # loses the same characters the text did, so none can join an opener on one side only.
    visible_raw = "".join(c for c in raw or "" if unicodedata.category(c) != "Cf")
    comments = max(0, visible_raw.count("<!--") - text.count("<!--"))
    return text, comments, parser.hidden


def without_workflow_markers(author: str, raw: str | None) -> str | None:
    """A comment's source without the tag a workflow opens it with, when the workflow bot wrote
    it; anyone else's is unchanged, so a person's copy of a tag is still hidden text."""
    if author != WORKFLOW_ACTOR:
        return raw
    # Only trailing space goes: an indented tag shows on GitHub as code, so it is not the tag.
    raw = (raw or "").rstrip()
    for tag in WORKFLOW_TAGS:
        if raw.startswith(tag):
            return raw[len(tag):]
    return raw


def clean(raw: str | None, rendered: str | None, where: str, removed: list[str]) -> str:
    """The visible text of one item; what was left out is added to `removed`, named by `where`."""
    text, html_comments, hidden = visible_text(raw, rendered)
    if html_comments or hidden:
        removed.append(f"{where}: {html_comments} HTML comments, {hidden} invisible characters")
    return text


def gh(arguments, payload=None):
    """gh's output for `arguments`, with `payload` as JSON on its input."""
    try:
        result = subprocess.run(
            ["gh", *arguments],
            input=json.dumps(payload) if payload is not None else None,
            capture_output=True,
            text=True,
            check=False,
            timeout=GH_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        command = " ".join(arguments)
        raise GhError(f"gh {command} gave no answer in {GH_TIMEOUT_SECONDS}s") from error
    if result.returncode != 0:
        raise GhError(f"gh {' '.join(arguments)} failed: {result.stderr.strip() or result.stdout}")
    return result.stdout


def pages(path: str) -> list[dict]:
    """Every item of a REST list, with full bodies. Pages are requested by number: `gh api
    --paginate` follows `repositories/<id>/...` links, which Claude Code's GitHub proxy refuses."""
    items: list[dict] = []
    page = 1
    while True:
        batch = json.loads(gh(["api", "-H", FULL_BODIES, f"{path}?per_page=100&page={page}"]))
        items += batch
        if len(batch) < 100:
            return items
        page += 1
